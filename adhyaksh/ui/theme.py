"""Design tokens and CSS. Colors are defined once here as CSS variables; nowhere else."""
from __future__ import annotations

TOKENS: dict[str, dict[str, str]] = {
    "light": {
        "bg": "#FAF9F5", "surface": "#FFFFFF", "subtle": "#F3F1EA", "border": "#E8E5DC",
        "text": "#1F1E1D", "muted": "#6B6860", "accent": "#C96442", "accent_strong": "#A8502F",
        "on_accent": "#FFFFFF", "success": "#2F6B3F", "warning": "#8A5A00", "error": "#A83232",
    },
    "dark": {
        "bg": "#262624", "surface": "#30302E", "subtle": "#3A3936", "border": "#44433F",
        "text": "#F5F4EE", "muted": "#A8A59B", "accent": "#C96442", "accent_strong": "#A8502F",
        "on_accent": "#FFFFFF", "success": "#7DBE8C", "warning": "#D9A441", "error": "#F0A0A0",
    },
}

# Streamlit's own widgets (chat input, camera input, progress bars, checkboxes, select arrows, metric pills,
# dataframes, which draw on a canvas that CSS cannot reach) take their colours from .streamlit/config.toml,
# [theme.light] / [theme.dark] and their .sidebar parts. Those values are these tokens; tests/test_theme.py checks
# that config.toml matches, and `python -m adhyaksh.ui.theme` prints the sections to paste after changing a token.
NATIVE = {
    "main": {"backgroundColor": "bg", "secondaryBackgroundColor": "subtle", "textColor": "text",
             "borderColor": "border", "primaryColor": "accent_strong", "linkColor": "accent",
             "codeBackgroundColor": "subtle", "dataframeHeaderBackgroundColor": "subtle",
             "dataframeBorderColor": "border"},
    "sidebar": {"backgroundColor": "subtle", "secondaryBackgroundColor": "surface", "textColor": "text",
                "borderColor": "border"},
}


def native_sections() -> dict[str, dict[str, str]]:
    """{"light": {...}, "light.sidebar": {...}, "dark": {...}, "dark.sidebar": {...}} for config.toml."""
    out = {}
    for mode in ("light", "dark"):
        out[mode] = {k: TOKENS[mode][t] for k, t in NATIVE["main"].items()}
        out[f"{mode}.sidebar"] = {k: TOKENS[mode][t] for k, t in NATIVE["sidebar"].items()}
    return out


def native_toml() -> str:
    return "\n".join(f"[theme.{name}]\n" + "\n".join(f'{k} = "{v}"' for k, v in vals.items()) + "\n"
                     for name, vals in native_sections().items())


FONT_UI = ('Inter, system-ui, "Segoe UI", "Noto Sans Devanagari", "Noto Sans Gujarati", '
           '"Nirmala UI", sans-serif')
FONT_SERIF = 'Georgia, "Source Serif 4", "Noto Serif Devanagari", "Noto Serif Gujarati", serif'
FONT_MONO = 'ui-monospace, "Cascadia Mono", Consolas, monospace'
# The brand wordmark: AGALE (static/fonts, served by Streamlit's static file serving, never from the network), then
# the serif stack so the name still reads well if the font file cannot be loaded.
BRAND = "ADHYAKSH"
FONT_BRAND = f'"Agale", {FONT_SERIF}'
# Relative to the page address, so it also works under a base URL path; enableStaticServing serves static/ at app/static.
FONT_FACE = ('@font-face{font-family:"Agale";src:url("app/static/fonts/agale.otf") format("opentype"),'
             'url("app/static/fonts/agale.ttf") format("truetype");font-weight:400;font-style:normal;font-display:swap}')


def resolve(theme: str) -> dict[str, str]:
    return TOKENS[theme if theme in TOKENS else "light"]


def _vars(name: str) -> str:
    body = ";".join(f"--{k.replace('_', '-')}:{v}" for k, v in TOKENS[name].items())
    return body + f";color-scheme:{name}"


def build_css(theme: str) -> str:
    """theme: 'light', 'dark', or '' (never chosen: light, but follow the OS preference)."""
    if theme in ("light", "dark"):
        root = f":root{{{_vars(theme)}}}"
    else:
        root = f":root{{{_vars('light')}}}@media (prefers-color-scheme: dark){{:root{{{_vars('dark')}}}}}"
    return f"<style>{root}{_STATIC}</style>"


_STATIC = f"""
{FONT_FACE}
:root{{--font-ui:{FONT_UI};--font-serif:{FONT_SERIF};--font-mono:{FONT_MONO};--font-brand:{FONT_BRAND};--radius:10px}}
html,body,[data-testid="stApp"]{{background:var(--bg);color:var(--text);font-family:var(--font-ui);
 font-size:15.5px;line-height:1.6;transition:background-color .18s,color .18s,border-color .18s}}
[data-testid="stHeader"]{{background:var(--bg)}}
footer,#MainMenu{{visibility:hidden}}
[data-testid="stMainBlockContainer"]{{max-width:1000px;padding-top:2.5rem}}
.stApp p,.stApp li,.stApp label,.stApp span,.stApp div[data-testid="stMarkdownContainer"],
.stApp h1,.stApp h2,.stApp h3,.stApp h4{{color:var(--text)}}
.stApp h1,.stApp h2,.stApp h3{{font-family:var(--font-serif);font-weight:500;letter-spacing:0}}
.stApp code,.stApp pre{{font-family:var(--font-mono);background:var(--subtle);color:var(--text)}}
[data-testid="stCaptionContainer"],.adhy-muted{{color:var(--muted)!important}}
*:focus-visible{{outline:2px solid var(--accent);outline-offset:2px}}
[data-testid="stSidebar"]{{background:var(--subtle);border-right:1px solid var(--border)}}
[data-testid="stSidebar"] [data-testid="stPageLink-NavLink"]{{border-radius:var(--radius);padding:.35rem .6rem}}
[data-testid="stSidebar"] [data-testid="stPageLink-NavLink"]:hover{{background:var(--border)}}
[data-testid="stSidebar"] [data-testid="stPageLink-NavLink"][aria-current="page"]{{
 background:var(--surface);border-left:3px solid var(--accent)}}
.adhy-brand{{font-family:var(--font-brand);font-weight:600;font-size:9.5rem;line-height:3.5;letter-spacing:.24em;
 color:var(--text)!important;margin:0 0 .9rem 0;padding-bottom:1.1rem;white-space:nowrap;
 background:linear-gradient(var(--accent),var(--accent)) left bottom/3.5rem 3px no-repeat}}
.adhy-brand::first-letter{{color:var(--accent)!important}}
/* Collapsed sidebar: only the first letter, in the same font, beside the button that opens the sidebar. */
.adhy-brand-mark{{display:none;position:fixed;top:17px;left:54px;z-index:999990;font-family:var(--font-brand);
 font-size:1.45rem;line-height:1;color:var(--accent);pointer-events:none}}
body:has([data-testid="stSidebar"][data-collapsed="true"]) .adhy-brand-mark{{display:block}}
.adhy-header{{border-bottom:1px solid var(--border);margin-bottom:1.5rem;padding-bottom:.75rem}}
.adhy-header h1{{margin:0;font-size:1.75rem}}
.adhy-header p{{margin:.25rem 0 0 0}}
.adhy-card{{background:var(--surface);border:1px solid var(--border);border-radius:var(--radius);
 padding:1rem 1.25rem;margin:.5rem 0}}
.adhy-card p{{margin:0}}
input,textarea,[data-baseweb="input"],[data-baseweb="textarea"],[data-baseweb="select"]>div{{
 background:var(--surface)!important;color:var(--text)!important;border-color:var(--border)!important;
 border-radius:var(--radius)}}
[data-baseweb="popover"],[data-baseweb="menu"],ul[role="listbox"]{{background:var(--surface)!important;
 color:var(--text)!important;border:1px solid var(--border)}}
.stButton>button,.stDownloadButton>button{{background:var(--surface);color:var(--text);
 border:1px solid var(--border);border-radius:var(--radius);box-shadow:none}}
.stButton>button:hover,.stDownloadButton>button:hover{{background:var(--subtle);border-color:var(--muted)}}
[data-testid="stBaseButton-primary"]{{background:var(--accent-strong);color:var(--on-accent);
 border:1px solid var(--accent-strong)}}
[data-testid="stBaseButton-primary"] *{{color:var(--on-accent)!important}}
.stButton>button[data-testid="stBaseButton-tertiary"]{{background:transparent;border:none;color:var(--muted);padding:.2rem .5rem}}
.stButton>button[data-testid="stBaseButton-tertiary"]:hover{{background:var(--subtle);color:var(--text)}}
[data-testid="stSidebar"] .adhy-conv-group{{display:block;color:var(--muted);font-size:.7rem;font-weight:500;margin:0;
 padding:.55rem 0 .15rem .5rem;line-height:1.3}}
[data-testid="stSidebar"] .st-key-convlist{{scrollbar-width:thin}}
[data-testid="stSidebar"] [class*="st-key-convrow_"]{{gap:0;border-radius:var(--radius)}}
[data-testid="stSidebar"] [class*="st-key-convrow_"]:hover{{background:var(--subtle)}}
[data-testid="stSidebar"] [class*="st-key-convrow_"] [data-testid="stButton"] button{{width:100%;justify-content:flex-start;
 padding:.2rem .5rem;min-height:1.7rem;border-color:transparent;background:transparent;color:var(--text);font-size:.84rem}}
[data-testid="stSidebar"] [class*="st-key-convrow_"] [data-testid="stButton"] button>div{{width:100%;justify-content:flex-start;
 text-align:left;overflow:hidden}}
[data-testid="stSidebar"] [class*="st-key-convrow_"] [data-testid="stButton"] button p{{white-space:nowrap;overflow:hidden;
 text-overflow:ellipsis;font-size:.84rem}}
[data-testid="stSidebar"] [class*="st-key-convrow_"] [data-testid="stButton"] button[kind="secondary"]{{background:var(--subtle)}}
[data-testid="stSidebar"] [class*="st-key-convrow_"] [data-testid="stButton"] button:hover{{background:transparent}}
[data-testid="stSidebar"] [class*="st-key-convrow_"] [data-testid="stPopover"]{{width:auto;flex:0 0 auto;opacity:0;transition:opacity .12s}}
[data-testid="stSidebar"] [class*="st-key-convrow_"]:hover [data-testid="stPopover"],
[data-testid="stSidebar"] [class*="st-key-convrow_"] [data-testid="stPopover"]:focus-within{{opacity:1}}
[data-testid="stSidebar"] [class*="st-key-convrow_"] [data-testid="stPopover"] button{{padding:.1rem .25rem;min-height:1.6rem;
 border:none;background:transparent;color:var(--muted)}}
[data-testid="stSidebar"] [class*="st-key-convrow_"] [data-testid="stPopover"] button>div:last-child{{display:none}}
[data-testid="stSidebar"] [class*="st-key-convconfirm_"]{{padding:.3rem .5rem;font-size:.82rem;background:var(--subtle);
 border-radius:var(--radius)}}
.st-key-voice_speaker{{position:absolute;width:1px;height:1px;overflow:hidden;opacity:0;pointer-events:none}}
[class*="st-key-actions_"]{{opacity:.55;transition:opacity .15s;margin-top:-.4rem}}
[class*="st-key-actions_"]:hover,[class*="st-key-actions_"]:focus-within{{opacity:1}}
[class*="st-key-actions_"] button{{padding:.15rem .35rem;min-height:1.8rem;border:none;background:transparent}}
button[data-baseweb="tab"]{{color:var(--muted)}}
button[data-baseweb="tab"][aria-selected="true"]{{color:var(--text)}}
[data-baseweb="tab-highlight"]{{background:var(--text)}}
[data-baseweb="tab-border"]{{background:var(--border)}}
[data-testid="stExpander"] details{{background:var(--surface);border:1px solid var(--border);
 border-radius:var(--radius)}}
[data-testid="stFileUploaderDropzone"]{{background:var(--surface);border:1px dashed var(--border);
 border-radius:var(--radius)}}
[data-testid="stAlert"]{{background:var(--surface);border:1px solid var(--border);
 border-radius:var(--radius);color:var(--text)}}
[data-testid="stToast"]{{background:var(--surface);color:var(--text);border:1px solid var(--border)}}
[data-testid="stTable"] table{{border-collapse:collapse;width:100%}}
[data-testid="stTable"] th{{background:var(--subtle);color:var(--text);border-bottom:1px solid var(--border);
 position:sticky;top:0}}
[data-testid="stTable"] td{{border-bottom:1px solid var(--border);color:var(--text)}}
[data-testid="stProgress"] div[role="progressbar"]{{height:4px;background:var(--border)}}
[data-testid="stChatMessage"]{{background:transparent}}
/* Chat layout as in ChatGPT, Claude and Gemini: a reply is plain text on the left; the user's message is a rounded
   bubble on the right (avatar on the far right), at most 75% of the column, with its actions under it. */
[data-testid="stChatMessage"]:has([data-testid="stChatMessageAvatarUser"]){{flex-direction:row-reverse;
 background:transparent}}
[data-testid="stChatMessage"]:has([data-testid="stChatMessageAvatarUser"]) [data-testid="stChatMessageContent"]{{
 display:flex;flex-direction:column;align-items:flex-end;min-width:0}}
[data-testid="stChatMessage"]:has([data-testid="stChatMessageAvatarUser"]) [data-testid="stChatMessageContent"]>[data-testid="stVerticalBlock"]{{
 align-items:flex-end;width:100%}}
[data-testid="stLayoutWrapper"]:has(>[class*="st-key-ububble_"]){{width:auto!important;max-width:75%;align-self:flex-end}}
[class*="st-key-ububble_"]{{background:var(--subtle);color:var(--text);border:1px solid var(--border);
 border-radius:18px 18px 4px 18px;padding:.55rem .95rem;width:auto!important;overflow-wrap:anywhere}}
[class*="st-key-ububble_"] [data-testid="stMarkdown"],[class*="st-key-ububble_"] [data-testid="stElementContainer"],
[class*="st-key-ububble_"] [data-testid="stMarkdownContainer"]{{margin:0!important}}
[class*="st-key-ububble_"] [data-testid="stMarkdownContainer"] p:last-child{{margin-bottom:0}}
[data-testid="stChatMessage"]:has([data-testid="stChatMessageAvatarUser"]) [data-testid="stLayoutWrapper"]:has(>[class*="st-key-actions_"]){{
 width:auto!important;align-self:flex-end}}
[data-testid="stChatMessage"]:has([data-testid="stChatMessageAvatarUser"]) [class*="st-key-actions_"]{{justify-content:flex-end}}
@media (max-width:640px){{[data-testid="stLayoutWrapper"]:has(>[class*="st-key-ububble_"]){{max-width:88%}}}}
[data-testid="stBottom"]>div,[data-testid="stChatInput"]{{background:var(--bg)}}
[data-testid="stChatInput"] textarea{{background:var(--surface)!important}}
.adhy-nav-section{{color:var(--muted);font-size:.72rem;font-weight:600;letter-spacing:.08em;text-transform:uppercase;
 margin:1rem 0 .15rem .6rem}}
.adhy-status{{color:var(--muted);font-size:.78rem;line-height:1.5;border-top:1px solid var(--border);
 margin-top:1.25rem;padding-top:.75rem}}
[data-testid="stMetric"]{{background:var(--surface);border:1px solid var(--border);border-radius:var(--radius);
 padding:.6rem .9rem}}
[data-testid="stDataFrame"]{{border:1px solid var(--border);border-radius:var(--radius)}}
"""


def sidebar_header() -> str:
    """Brand and Light/Dark switch at the top of the sidebar. Returns the saved theme."""
    import streamlit as st

    from adhyaksh import config

    saved = config.get("theme")
    if "theme_toggle" not in st.session_state:
        st.session_state["theme_toggle"] = saved == "dark"
    with st.sidebar:
        st.markdown(f'<p class="adhy-brand">{BRAND}</p>', unsafe_allow_html=True)  # live text in the AGALE font
        is_dark = st.toggle("Dark mode", key="theme_toggle")
    chosen = "dark" if is_dark else "light"
    if is_dark != (saved == "dark"):
        config.set_value("theme", chosen)
        saved = chosen
    return saved


NATIVE_CHOICE = {"light": "Light", "dark": "Dark", "": "System"}


def sync_script(theme: str, paths: list[str]) -> str:
    """Make Streamlit's own widgets use the same mode as the sidebar switch. Streamlit keeps the chosen appearance
    ("Light", "Dark" or "System") in the browser's localStorage, one key per page address, and reads it when the
    page loads; this writes the wanted value for every page and reloads once if the open page was showing the
    other one. Never chosen: "System", so both the CSS and the widgets follow Windows."""
    import json
    want = json.dumps(NATIVE_CHOICE.get(theme, "System"))
    keys = json.dumps([f"stActiveTheme-{p}-v2" for p in paths])
    return (f"<script>(() => {{ try {{ const want = {json.dumps(want)}, keys = {keys};"
            " const here = 'stActiveTheme-' + window.location.pathname + '-v2';"
            " const before = window.localStorage.getItem(here);"
            " for (const k of keys.concat([here])) { if (window.localStorage.getItem(k) !== want) window.localStorage.setItem(k, want); }"
            " if (before !== want && !window.sessionStorage.getItem('adhyThemeReload')) {"
            "  window.sessionStorage.setItem('adhyThemeReload', '1'); window.location.reload(); }"
            " else { window.sessionStorage.removeItem('adhyThemeReload'); }"
            " } catch (e) {} })();</script>")


def inject(theme: str, paths: list[str] | None = None) -> None:
    import streamlit as st

    # The CSS, plus the first letter of the brand that shows only while the sidebar is collapsed (same element: no gap).
    st.markdown(build_css(theme) + f'<div class="adhy-brand-mark" aria-hidden="true">{BRAND[0]}</div>',
                unsafe_allow_html=True)
    st.html(sync_script(theme, paths or ["/"]), unsafe_allow_javascript=True)


if __name__ == "__main__":  # print the native theme sections for .streamlit/config.toml
    print(native_toml())
