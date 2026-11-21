---
name: WhereIsMyGB
description: Windows disk-space advisor drawn like a motherboard's silkscreen
colors:
  # dark = matte black PCB, light = white-edition PCB. Values live in src/whereismygb/gui/theme.py.
  dark-board: "#111312"
  dark-zone: "#161918"
  dark-pad: "#1D2120"
  dark-silk: "#E9ECEA"
  dark-silk-2: "#AEB5B1"
  dark-silk-3: "#8C938F"
  dark-trace: "#2C312F"
  dark-rule: "#4A514D"
  dark-gold: "#D4A84B"
  dark-gold-ink: "#141210"
  dark-gold-soft: "#2A2518"
  dark-led-safe: "#4CC985"
  dark-led-check: "#F0AE3C"
  dark-led-risk: "#FF6B5E"
  dark-tint-safe: "#13221A"
  dark-tint-check: "#261F10"
  dark-tint-risk: "#2B1715"
  dark-box: "#6E7672"
  light-board: "#F3F4F2"
  light-zone: "#FBFBFA"
  light-pad: "#E9ECE9"
  light-silk: "#121413"
  light-silk-2: "#3F4542"
  light-silk-3: "#5B625E"
  light-trace: "#D6DAD7"
  light-rule: "#9AA19D"
  light-gold: "#C9962F"
  light-gold-ink: "#121413"
  light-gold-text: "#7A5810"
  light-gold-soft: "#F1E6CC"
  light-led-safe: "#0B6E37"
  light-led-check: "#8A5800"
  light-led-risk: "#B42318"
  light-tint-safe: "#E3EFE6"
  light-tint-check: "#F4EBD8"
  light-tint-risk: "#F7E4E1"
  light-box: "#737B77"
typography:
  label:
    fontFamily: "Bahnschrift SemiCondensed, Bahnschrift, Malgun Gothic"
    fontSize: "11.5px"
    fontWeight: 600
    letterSpacing: "0.06em"
  figure:
    fontFamily: "Bahnschrift, Malgun Gothic"
    fontWeight: 600
  heading:
    fontFamily: "Bahnschrift SemiCondensed, Bahnschrift, Malgun Gothic"
    fontSize: "22px"
    fontWeight: 600
  body:
    fontFamily: "Segoe UI Variable Text, Segoe UI, Malgun Gothic"
    fontSize: "14px"
    fontWeight: 400
  data:
    fontFamily: "Cascadia Mono, Consolas"
    fontSize: "12px"
rounded:
  none: "0px"
  pad: "2px"
spacing:
  xs: "4px"
  s: "8px"
  m: "12px"
  l: "16px"
  xl: "24px"
  xxl: "32px"
components:
  button-primary:
    backgroundColor: "{colors.dark-gold}"
    textColor: "{colors.dark-gold-ink}"
    rounded: "{rounded.pad}"
    padding: "10px 22px"
  button-secondary:
    backgroundColor: "transparent"
    textColor: "{colors.dark-silk}"
    rounded: "{rounded.pad}"
    padding: "8px 16px"
---

# WhereIsMyGB design system

THESIS: the PC's own hardware tells you where the space went. The screen is a board, not a dashboard: no cards, no pastel boxes, no icon tiles, no friendly hero headline. Areas are outlined like component footprints; status is an LED; numbers are measurements.
OWN-WORLD: matte black (dark) or white-edition (light) solder mask, silkscreen ink for text and hairline outlines, gold contact colour only on things you can press, three flat debug-LED colours for grades. DIN lettering (Bahnschrift) for labels and figures.
STORY: the user sees which drive is full, where the gigabytes sit by grade, and moves the safe ones to the Recycle Bin. They never mistake a grade, because every LED has its word.
FIRST VIEWPORT: drives page = stacked M.2-label strips, one per drive, each with designator, capacity map and free space at the right; gold "Scan" at the bottom right. Results page = one full-width memory map split by grade, then the size-ranked table with a detail column.
FORM: motherboard silkscreen (grounded list #7; roll key 2231faa7). Decided 2026-11-22 by the user, replacing the rounded-card look (docs/adr/0015).

## Overview

- Mode: **Operate**. The task (where did the space go, what is safe to move) outranks expression. The world lives in precise details: outlines, designators, LEDs, figures.
- Physical scene: a PC gamer or developer at their desk, often in the evening, the disk-full warning just appeared. Dark and light both ship and follow the Windows setting; dark is the board people see through their case window.
- Refused defaults: rounded cards, three pastel stat boxes, sparkle icons, icon tiles, pill nav highlight, blue SaaS accent, greeting-style headlines, neon glow.

## Colors

- **Board** (`bg`) is the page. **Zone** (`panel`) is a slightly lifted area for the nav rail, table body, bottom bar and dialogs. **Pad** (`panel2`) is hover and pressed fill.
- **Silk** (`ink`, `ink2`, `ink3`) is all text and icons. Body text uses silk; meta uses silk-3 (≥4.5:1 everywhere).
- **Trace** (`line`) separates rows and zones. **Rule** (`rule`) draws footprint outlines (drive strips, memory map frame, secondary buttons, inputs). **Box** (`box`) outlines empty check boxes (≥3:1).
- **Focus**: keyboard focus only, a 2 px outline in `link` (gold-text in light, gold in dark; ≥4.5:1). The gold primary button takes a silk outline instead.
- **Gold** appears only on pressable things: the primary button fill, checked check boxes, the active nav pad, links (light mode uses `gold-text` for link text; gold fill keeps dark text).
- **LEDs**: safe green, check amber, risk red. They are flat squares, never glowing, and always sit next to their word (안전 / 확인 필요 / 위험). Grade tints (`*_bg`) are near-black / near-white washes used only behind the memory-map legend hover and banners.

## Typography

- **Labels** (silkscreen): Bahnschrift SemiCondensed 600, small, letter-spaced, uppercase for Latin text (Korean is set at the same size and weight without spacing). Used for section labels, column headers, designators, nav items.
- **Figures**: Bahnschrift 600, tabular, right-aligned in tables. GB values are the loudest type on any screen.
- **Headings**: Bahnschrift SemiCondensed 600, 22 px on pages, 18 px in the detail column. Short nouns, not sentences.
- **Body**: Segoe UI Variable 14 px for explanations and dialogs.
- **Data**: Cascadia Mono 12 px only for real paths, rule ids and commands.

## Layout

- 4-px grid. Page margin 32 px; groups separated by 24 px; inside a footprint 12-16 px.
- Nav rail 220 px, separated by one trace line. Content left-aligned; no centred hero.
- Results: memory map (full width) → table (flex) | detail column (360 px) separated by a vertical trace, not a card.
- Bottom action bar: trace line on top, counts on the left in figures, gold primary button on the right.

## Elevation & Depth

- Flat. No drop shadows, no glass, no blur. Depth comes from zone vs board fill and outlines only. Dialogs are a zone-filled rectangle with a rule outline.

## Shapes

- Radius 0 for footprints, tables, banners, inputs; 2 px for buttons and check boxes (solder pads). Footprints may carry a pin-1 mark: a small filled triangle in the top-left corner.
- LED: 8 × 8 px square (10 px in the memory-map legend).

## Components

- **Nav item**: label text in silk-2 with an 8 px empty pad (rule outline) before it; active = silk text + the pad filled gold. No filled pill. Compact rail: icon only, gold pad at the left edge.
- **Drive strip** (100 px, stacked 12 px apart): rule outline, pin-1 mark; left: drive letter large in figures + name, "SSD · WINDOWS DRIVE" label and last scan; middle: segmented capacity bar (7 px pitch, used segments in silk-2, low-space in risk LED colour with "■ 공간 부족") and usage line; right: free GB in figures with "남음" label; check box at the far right. Checked = gold outline + gold check. Unavailable drives (76 px): trace outline, silk-3 text, lock and reason line, no check box.
- **Scan footprint**: rule outline + pin-1; name, LED + state word (running = check LED, done = safe, failed = risk, waiting = empty pad); segmented track with a lit block sweeping across; counters in figures; steps "01 · 02" with LEDs.
- **Memory map**: one bar inside a rule frame, split proportionally into safe / check / risk segments with 2 px board gaps, a 5-tick scale under it; under that a legend row of LED + word + GB (right) and meaning + count (second line) per grade. A legend entry filters the table: the chosen one gets a 2 px gold underline, the others an empty LED and silk-3 text, and their map segments become outlines. Hover = the grade tint.
- **Table row** (56 px, column header GRADE / NAME / SIZE above): check box · LED + grade word with the subcategory under it · name with the description (and the AI guess) under it · thin size bar · size figure. Hover = pad fill; selected = gold-soft fill (full row, no side stripe).
- **AI strip**: one line with a ruled "AI" tag, plain text, link. No sparkle.
- **Buttons**: primary gold fill + gold-ink text; secondary transparent with rule outline; link = gold text, underline on hover.
- **Check box**: 16 px square pad, rule outline; checked = gold fill with gold-ink tick.

## Do's and Don'ts

- Do say facts: "23개 · 295.5 GB", "드라이브", "휴지통으로 옮기기". Don't greet or narrate ("~를 찾았어요").
- Do pair every LED with its word. Don't use colour alone.
- Do keep gold for pressable things. Don't colour headings, numbers or decoration gold.
- Don't use cards, shadows, rounded boxes, icon tiles, sparkles, emoji, gradients or glow.
