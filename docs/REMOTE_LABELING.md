# Remote labeling

Label from any computer or tablet, on a private Claude page only you can open.

- Same screen as label.bat, without the replay button.
- Laps go up to this project's private files. Labels are saved privately as you go.
- Claude brings your remote labels into your sheets. A label you made at home is never overwritten.
- Each label records where it was made (`labeled_on`: home or remote), so we can check both give the same quality.

## Appendix: how it works
1. `app/export_remote.py --root . --out <folder>` writes one JSON per item (the data the screen shows). Claude puts it in the project's `remote-labeling/` folder. It also writes the driver profile (`profile/`: all laps, last 30 days, each month), so the Profile tab works there too, on a phone as well. Pass `--as-of <the day the laps were copied>`.
2. `app/build_remote_page.py` turns `label_app.html` into the remote page by swapping its server calls for `app/remote_page_shim.js`. Rebuild and republish after any change to the labeling screen.
3. The page saves one record per item (`sheet`, `item_id`, `labels`, `saved_at`) in its own storage, readable and writable only by its owner.
4. `app/import_remote_labels.py --root . remote_labels.json` adds those labels to the local sheets where an item has no label yet; conflicts are listed, home wins.
5. Home only: replays, rebuilding sheets, making the blind relabel and third review sheets, checking agreement.
