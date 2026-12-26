# Archives website preview

From the repository root with Python 3.12, run

```sh
python website/preview.py
```

Open [the local preview](http://127.0.0.1:8847/) in a current browser.
The **Example data** label marks a fictional harbour with six rules. No installation
of packages, game files, account or internet connection is needed.

1. Select **Harbour** and then **Gate lanterns**.
2. Open **The lantern lights when the gate opens.** Its status is **Built**.
3. Use **Copy link** and open it in a new tab. The link works on your computer
   while the preview runs. You can also share just the fragment
   `#v=3.29&rule=example.lantern.light` with someone running their own copy.
4. Go **Back** in the original tab. Open the other lantern rule to see a **Verified**
   example with dated evidence. The **Guide** explains all five statuses.

Press **Ctrl+C** in the terminal to stop. Restart after edits. If the port is in use,
run `python website/preview.py --port 0` and open the address printed in the terminal.

## Changing the preview

Edit [site/](site/) for the page, navigation and themes. The launcher copies only the
files named in [preview.py](preview.py) and [fixtures/data.json](fixtures/data.json)
into a temporary folder. It serves that folder on loopback and removes it on shutdown.
Add new assets to the list and document their origin and redistribution rights here.
Keep all requests local. The preview has no analytics, submissions or publishing step.

The example format covers one current version. Each system belongs to an area and
has a stable prefix, a single current era and a set of rules. Use unique rule IDs
under the prefix so links keep working. Write fictional sources and test results.
Keep live exports, personal information and game content out of examples and tests.

The score counts `done` and `verified` once each. A verified example needs a dated
test description. The total also includes `partial`, `differs` and `missing`.
Pointers, skipped or unassessed rules, server systems and custom content do not count.
This preview does not interpret historical versions or the full live dataset.

## Checks

Run the website checks separately from the catalogue tests.

```sh
python -m unittest discover -s website/tests -v
```

The tests check the example format and the files the server exposes. The browser
test runs at narrow and wide window sizes with an isolated profile. It uses
`google-chrome` on the command path by default. If it reports a skip, set
`ARCHIVES_BROWSER` to a Chrome or Edge executable and repeat the command.
For example, in Windows PowerShell with Edge installed in its usual location, run

```powershell
$env:ARCHIVES_BROWSER = "${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe"
python -m unittest discover -s website/tests -v
```

## Credits

The interface, candle mark, guide and fictional examples are original work by
LocalExile Archives contributors under the [MIT license](../LICENSE).

The two Latin variable font files (regular and italic) are the existing Archives
copies of [Literata](https://github.com/googlefonts/literata), copyright 2017
The Literata Project Authors. The [SIL Open Font License 1.1](site/fonts/OFL.txt)
permits bundling and redistribution with its notice. Both fonts are included
unchanged and retain that license.
