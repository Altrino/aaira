# Labeling screen: visibility standards

Check every UI change against these before it ships.

**Screens:** take screenshots at 1280×690 (his laptop browser) and 1600×1000, both at 2× zoom. Then look closely at every part that changed.

**Form**
- Nothing is clipped, cut off or overlapping, including outlines, focus rings and the remote page's chat button.
- Controls stay in place. Buttons don't move when boxes open or the content changes length.
- Rows and grids line up, with even gaps.

**Contrast**
- Text: at least 4.5:1 against its background. Small grey text uses #6b7280 or darker on white.
- Borders, empty boxes and icons that carry meaning: at least 3:1 (#8a93a3 or darker on white).
- State is never shown by color alone. Pair the color with a shape, border or fill.

**Formatting**
- Labels never run together. Axis ticks have at least 70 px between them.
- Rows wrap instead of hiding controls off the edge.
- The page itself never scrolls. Only panels scroll inside.
