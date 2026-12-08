# Sanzo Wada colour combinations

The 348 colour combinations (120 of two colours, 120 of three, 108 of four) and 159 named colours from Sanzo Wada's "A Dictionary of Colour Combinations". How to use them on a page: `guidelines/ui.md#colour`.

## Source

- Data: `colors.json`, copied byte for byte from <https://github.com/mattdesl/dictionary-of-colour-combinations/blob/c142bd0bc8049ea48db4da5eb397981f047e8ef4/colors.json> (sha256 `555f11c32eb8133078fd470dd7d5320533aaa8b636f12fa06a8dd3d0ee2703b4`).
- Licence: MIT, Copyright (c) 2020 Matt DesLauriers; the full text is `LICENSE.md` beside this file. That dataset builds on the one compiled by Dain M. Blodorn Kim (<https://github.com/dblodorn/sanzo-wada>, also MIT).
- Retrieved: 2026-12-07.
- Never edit a value by hand. To update, replace `colors.json` with the upstream file and change the commit, the checksum and the date above.

## Shape

`colors.json` is an array of 159 colours in the book's order. Each has `name`, `hex`, `rgb`, `cmyk`, `lab`, `swatch` (the book's chapter, 0 to 5) and `combinations` (the numbers, 1 to 348, of the combinations the colour belongs to). The hex values are a conversion from the book's CMYK inks and are close to the print, not exact.

## One combination by number

```sh
jq -r --argjson n 198 '.[] | select(.combinations | index($n)) | "\(.hex)  \(.name)"' ~/.claude/metalm/guidelines/palettes/sanzo-wada/colors.json
```

prints

```
#ae5224  Burnt Sienna
#ffdd00  Apricot Yellow
#489b6e  Green
```
