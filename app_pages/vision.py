"""Object Detection page: camera snapshot or uploaded image, YOLOv8n detection."""
from __future__ import annotations

import hashlib
import io
import streamlit as st
from PIL import Image, ImageDraw

from adhyaksh.services import vision as svc
from adhyaksh.ui import components as ui
from adhyaksh.ui import thinking

ui.wide()
ui.page_header("Object Detection", "Detect objects in a camera snapshot or uploaded image.")

MODEL_CHOICES = {"fast": "Fast (yolov8n)", "balanced": "Balanced (yolov8s)", "accurate": "Accurate (yolov8m)"}

col_model, col_imgsz = st.columns(2)
with col_model:
    model_choice = st.selectbox("Detection model", list(MODEL_CHOICES),
                                format_func=lambda k: MODEL_CHOICES[k],
                                index=list(MODEL_CHOICES).index(svc.get("vision_model") or "balanced"))
with col_imgsz:
    imgsz = st.selectbox("Image size", [640, 960],
                         index=[640, 960].index(int(svc.get("vision_imgsz") or "640")))

conf = st.slider("Confidence threshold", 0.10, 0.80, 0.25, 0.05)

MODES = {
    "standard": "Standard (80 everyday object types)",
    "tiled": "Small objects (scans the image in tiles, slower)",
    "open": "Any object I name (YOLO-World, needs a one-time download)",
}
mode = st.radio("Detection mode", list(MODES), format_func=lambda k: MODES[k], horizontal=False)
open_classes: list[str] = []
if mode == "open":
    typed = st.text_input("Objects to look for, separated by commas",
                          placeholder="mug, stapler, red pen, houseplant", max_chars=300)
    open_classes = svc.detector_parse_classes(typed)
    st.caption("Open-vocabulary detection is less reliable than the standard detector. "
               f"It needs about 400 MB of one-time downloads (YOLO-World weights and the CLIP text encoder).")
also_named = st.checkbox("Also name other things in the picture (1000 general categories)", value=False)
read_text = st.checkbox("Read the text in the picture (OCR, offline)", value=False,
                        help="Reads printed Latin-script text (English, numbers, romanised Hindi and Gujarati). "
                             "Devanagari and Gujarati script need Tesseract with the hin and guj language data.")

tab_camera, tab_upload = st.tabs(["Camera", "Upload image"])

if "vision" not in st.session_state:
    st.session_state["vision"] = {}
state = st.session_state["vision"]


def _cache_key(image_bytes: bytes) -> str:
    return hashlib.sha1(image_bytes).hexdigest()


def render(key: str, file) -> None:
    """Render one input source: detect, draw, descriptions, Closest match, Details."""
    detections = None
    image_bytes = None
    if file is not None:
        image_bytes = file.getvalue()

    ck = state.get(key)
    if image_bytes is not None:
        new_key = f"{_cache_key(image_bytes)}:{conf}:{imgsz}:{model_choice}:{mode}:{'|'.join(open_classes)}"
        if ck is None or ck.get("key") != new_key:
            def _detect():
                if mode == "tiled":
                    return svc.detector_detect_tiled(image_bytes, conf=conf, imgsz=imgsz, model_choice=model_choice)
                if mode == "open":
                    return svc.detector_detect_open_vocab(image_bytes, open_classes, conf=min(conf, 0.3), imgsz=imgsz)
                return svc.detector_detect(image_bytes, conf=conf, imgsz=imgsz, model_choice=model_choice)
            _box = st.empty()  # detection runs in a background thread; the page shows the live thinking state
            detections = thinking.run(_detect, _box, label="Finding objects in the image")
            _box.empty()
            state[key] = {"key": new_key, "bytes": image_bytes, "detections": detections}
        else:
            detections = ck.get("detections")
            image_bytes = ck.get("bytes")
    else:
        state[key] = None

    if image_bytes is None or detections is None:
        return

    error = [d for d in detections if "error" in d]
    if error:
        st.error(error[0]["error"])
        return

    img = Image.open(io.BytesIO(image_bytes)).convert("RGB")
    draw = ImageDraw.Draw(img)
    for d in detections:
        x1, y1, x2, y2 = d["box"]
        draw.rectangle([x1, y1, x2, y2], outline="red", width=3)
        draw.text((x1, max(0, y1 - 14)), f'{d["label"]} {d["confidence"]:.0%}', fill="red")
    st.image(img, caption="Detected objects", width="stretch")
    st.markdown(svc.scene_describe(image_bytes, detections)["summary"])
    if read_text:
        _box = st.empty()
        _ocr = thinking.run(lambda: svc.ocr_read(image_bytes), _box, label="Reading the text (OCR)")
        _box.empty()
        if not _ocr.ok:
            st.info(_ocr.message)
        elif _ocr.data["text"].strip():
            st.markdown("**Text in the picture**")
            st.code(_ocr.data["text"], language=None)
        else:
            st.caption("No printed text was found.")

    if not detections:
        st.info("No objects found. Try better light, or move the camera closer to the object.")
        # Classifier fallback when detection found nothing
        fallback = svc.detector_classify(image_bytes, imgsz=imgsz)
        if isinstance(fallback, str):
            st.info(fallback)
        elif fallback:
            st.markdown("**Closest match** — best guess for the main object in the image:")
            for g in fallback[:3]:
                wiki = svc.descriptions_wikipedia(g["label"])
                st.markdown(
                    f"**{g['label']}** — {g['confidence']:.0%}.\n"
                    f"{svc.descriptions_describe(g['label'])}{wiki}"
                )
        return

    grouped: dict[str, list[dict]] = {}
    for d in detections:
        grouped.setdefault(d["label"], []).append(d)
    for label, items in grouped.items():
        best = max(items, key=lambda x: x["confidence"])
        wiki = svc.descriptions_wikipedia(label)
        st.markdown(
            f"**{label}** — {len(items)} found, best confidence {best['confidence']:.0%}.\n"
            f"{svc.descriptions_describe(label)}{wiki}"
        )

    if also_named:
        named = svc.detector_classify(image_bytes, imgsz=imgsz)
        if isinstance(named, str):
            st.info(named)
        elif named:
            st.markdown("**Other things this picture may show** (general categories, whole image):")
            st.markdown("\n".join(f"- {g['label']} - {g['confidence']:.0%}" for g in named[:5]))

    # Collapsible Details section
    w, h = img.size
    bright = svc.detector_average_brightness(image_bytes)
    raw = svc.detector_detect_raw(image_bytes, model_choice=model_choice)
    camera_bytes = len(image_bytes) if key == "camera" else None
    model_name = svc.DETECTION_MODELS.get(model_choice, model_choice)
    with st.expander("Details", expanded=False):
        st.markdown(f"- Size: {w} × {h} pixels")
        st.markdown(f"- File size: {len(image_bytes)} bytes")
        if bright is not None:
            st.markdown(f"- Average brightness: {bright:.0f} / 255")
        else:
            st.markdown("- Average brightness: unreadable")
        st.markdown(f"- Model: {model_name} ({MODES[mode]})")
        st.markdown(f"- Confidence threshold: {conf:.0%}")
        if camera_bytes is not None:
            st.markdown(f"- Camera bytes read: {camera_bytes}")
        st.markdown("**Raw detections (confidence ≥ 0.05, top 5):**")
        if raw:
            for d in raw:
                st.markdown(f"  - {d['label']} — {d['confidence']:.0%}")
        else:
            st.markdown("  - none")


with tab_camera:
    render("camera", st.camera_input("Take a snapshot"))

with tab_upload:
    render("upload", st.file_uploader("Choose an image", type=["jpg", "jpeg", "png", "webp"]))

if state.get("camera") is None and state.get("upload") is None:
    st.info("Take a snapshot or upload an image.")
