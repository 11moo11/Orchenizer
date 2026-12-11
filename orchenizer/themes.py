"""Built-in colour themes. Each is a set of CSS variables; users can add more with custom CSS."""
THEMES = {
    "dark": {"label": "Dark", "bg": "#15171a", "fg": "#e6e6e6", "muted": "#8b929a", "card": "#1e2126",
             "border": "#2b3036", "input": "#15171a", "btn": "#2b3036", "go": "#2f6f4f", "warn": "#d9a441",
             "new": "#6f5a2f", "match": "#2f4f6f"},
    "light": {"label": "Light", "bg": "#f4f5f7", "fg": "#1d2125", "muted": "#68707a", "card": "#ffffff",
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
VARS = ("bg", "fg", "muted", "card", "border", "input", "btn", "go", "warn", "new", "match")


def css() -> str:
    return "\n".join(
        f'html[data-theme="{k}"]{{color-scheme:{"light" if k == "light" else "dark"};'
        + "".join(f"--{v}:{t[v]};" for v in VARS) + "}"
        for k, t in THEMES.items()
    )
