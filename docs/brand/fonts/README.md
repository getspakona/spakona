# spakona font pack

Two typefaces, both under the SIL Open Font License 1.1 (free for commercial use; licences in `licenses/`).

| Role | Font | Use it for | Don't use it for |
|---|---|---|---|
| Display / wordmark | **Monoton** (Vernon Adams) | The "spakona" wordmark, hero headings, stickers | Body text, UI labels, anything under ~24px — the inline stripes fill in |
| Body / UI | **Inter** (variable, weights 100–900) | Docs, README, website copy, CLI help, buttons | — |

For the logo itself, use the outlined files in the logo pack (`spakona-wordmark-outlined.svg`, `spakona-lockup-*.svg`). They don't need the font installed.

## 1. Install on your Mac (Figma, Framer, Keynote, etc.)

1. Open `fonts/`.
2. Double-click `Monoton-Regular.ttf` → **Install Font**.
3. Double-click `Inter-Variable.ttf` → **Install Font**.
4. Restart Figma / Framer so they pick the fonts up.

## 2. Website — quickest (Google Fonts)

```html
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&family=Monoton&display=swap" rel="stylesheet">
```

## 3. Website — self-hosted (no Google requests)

Copy `fonts/` and `fonts.css` into your site, then:

```html
<link rel="stylesheet" href="/fonts.css">
```

`fonts.css` also defines the brand colour variables (`--spakona-pink`, `--spakona-cyan`, …) and two helpers: `.wordmark` / `.display` (Monoton) and the Inter body default.

## 4. Framer

Site settings → Fonts → Custom fonts → upload `Monoton-Regular.woff2` and `Inter-Variable.woff2` (or pick both from Framer's Google Fonts list).

## Files

```
fonts/Monoton-Regular.ttf      desktop install
fonts/Monoton-Regular.woff2    web
fonts/Inter-Variable.ttf       desktop install
fonts/Inter-Variable.woff2     web
fonts.css                      @font-face + brand colour variables
licenses/                      OFL 1.1 licence texts — keep these with the fonts
```

Sources: Monoton and Inter from the google/fonts repository (`ofl/monoton`, `ofl/inter`). The `.woff2` files are straight format conversions of those TTFs, nothing else changed.
