"""Built-in colour themes. Each is a set of CSS variables; users can add more with custom CSS."""
DEFAULT_THEME = "crate"

THEMES = {
    "crate": {"label": "Record Store", "bg": "#2b1a0f", "fg": "#f4e4c1", "muted": "#c4ab80", "card": "#f3e3c0",
              "border": "#d8c08e", "input": "#fff7e3", "btn": "#ecd49b", "go": "#667f1f", "warn": "#c2491a",
              "new": "#f0b429", "match": "#2f7d78", "ink": "#2a180d", "inkm": "#6b5436", "accent": "#e8892b",
              "bar": "rgba(30,17,9,.94)", "edge": "#1b0f07", "shadow": "rgba(0,0,0,.5)",
              "panel": "#d7d2c2", "panel2": "#bdb7a4", "key": "#efebdf", "key2": "#d2ccb9",
              "lcdbg": "#13160e", "lcdfg": "#ffab38", "led": "#ff6a2b"},
    "sleeve": {"label": "Sleeve (light)", "bg": "#eadbb8", "fg": "#2a180d", "muted": "#6b5436", "card": "#fffaf0",
               "border": "#cdb98a", "input": "#ffffff", "btn": "#f1e0b3", "go": "#5f7f1e", "warn": "#b8431a",
               "new": "#f2b72a", "match": "#2f7d78", "ink": "#2a180d", "inkm": "#6b5436", "accent": "#d8741f",
               "bar": "rgba(234,219,184,.95)", "edge": "#2a180d", "shadow": "rgba(60,35,15,.28)",
               "panel": "#e7e0cd", "panel2": "#c9c1a8", "key": "#f7f3e8", "key2": "#ddd6c1",
               "lcdbg": "#15180f", "lcdfg": "#ffa930", "led": "#ff6a2b"},
    "dark": {"label": "Modern dark", "bg": "#15171a", "fg": "#e6e6e6", "muted": "#8b929a", "card": "#1e2126",
             "border": "#2b3036", "input": "#15171a", "btn": "#2b3036", "go": "#2f6f4f", "warn": "#d9a441",
             "new": "#6f5a2f", "match": "#2f4f6f"},
    "light": {"label": "Modern light", "bg": "#f4f5f7", "fg": "#1d2125", "muted": "#68707a", "card": "#ffffff",
              "border": "#d9dde2", "input": "#ffffff", "btn": "#e8ebef", "go": "#2e8b57", "warn": "#a86b00",
              "new": "#f0dca8", "match": "#bcd6f0"},
    "midnight": {"label": "Midnight", "bg": "#0b1020", "fg": "#dfe6ff", "muted": "#7f8bb3", "card": "#141b33",
                 "border": "#26305a", "input": "#0b1020", "btn": "#1d2750", "go": "#3b6fe0", "warn": "#f0b429",
                 "new": "#5a4a1f", "match": "#1f4a5a"},
    "solarized": {"label": "Solarized", "bg": "#002b36", "fg": "#93a1a1", "muted": "#657b83", "card": "#073642",
                  "border": "#0f4a58", "input": "#002b36", "btn": "#0f4a58", "go": "#2aa198", "warn": "#b58900",
                  "new": "#5c4a00", "match": "#1b4f72"},
    "contrast": {"label": "High contrast", "bg": "#000000", "fg": "#ffffff", "muted": "#c0c0c0", "card": "#000000",
                 "border": "#ffffff", "input": "#000000", "btn": "#202020", "go": "#007a33", "warn": "#ffd400",
                 "new": "#7a5c00", "match": "#00478a"},
}
# Variables the newer themes set explicitly; the plain ones inherit sensible values from their basics.
_DERIVED = {"ink": "fg", "inkm": "muted", "accent": "go", "bar": "bg", "edge": "border",
            "panel": "card", "panel2": "border", "key": "btn", "key2": "border", "lcdfg": "accent", "led": "accent"}
for _t in THEMES.values():
    for _k, _src in _DERIVED.items():
        _t.setdefault(_k, _t[_src])
    _t.setdefault("shadow", "rgba(0,0,0,.35)")
    _t.setdefault("lcdbg", "#0b0d09")
VARS = ("bg", "fg", "muted", "card", "border", "input", "btn", "go", "warn", "new", "match",
        "ink", "inkm", "accent", "bar", "edge", "shadow", "panel", "panel2", "key", "key2", "lcdbg", "lcdfg", "led")


def css() -> str:
    return "\n".join(
        f'html[data-theme="{k}"]{{color-scheme:{"light" if k in ("light", "sleeve") else "dark"};'
        + "".join(f"--{v}:{t[v]};" for v in VARS) + "}"
        for k, t in THEMES.items()
    )
