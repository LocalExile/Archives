# Archives website preview

From the repository root with Python 3.12, run

```sh
python website/preview.py
```

Open [the local preview](http://127.0.0.1:8847/) in a current browser.
The **Example data** label marks a fictional harbour with six current rules. No installation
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

## Explore the site

| Try this | What to check |
| --- | --- |
| Select **Partly built** on the dashboard | One rule remains. Filtering keeps the score for the whole area visible. |
| Open **Timeline**, then **3.28** and **Gate lanterns** | The keeper uses a crank. The earlier wick rule ended when 3.28 started. |
| Search Archives for `bell` | Follow issue 17 to pull request 32, then open the file and its related rules. |
| Open **Architecture** and choose **Shared stats** | Follow `signal_range` to its two files. Use **Code** to find the method `OpenGate`. |
| Open **Stats**, select **Item Inspector**, then **Use example** | Four lines match, one is ambiguous and one has no match. Follow a result to its evidence. |

The inspector accepts text. Each `#` stands for a number. A line may match several possible
definitions or a single definition involving several stats. The draft stays in memory when
you open a stat and go back. **Clear** or reload to discard it. Pasted text stays out of
links and storage. A deliberate search in a search box does appear in the link.

The main page uses fragment links such as `#tab=activity&issue=17` and `#tab=stats&stat=103`.
Old `/stats` and `/stats.html` bookmarks open the same stat tools in the main page.

## Changing the preview

Edit [site/](site/) for the page, navigation and themes. The launcher copies only the
files named in [preview.py](preview.py) and [fixtures/data.json](fixtures/data.json)
into a temporary folder. It serves that folder on loopback and removes it on shutdown.
Add new assets to the list and document their origin and redistribution rights here.
Keep all requests local. The preview has no analytics, submissions or publishing step.

All examples in [fixtures/](fixtures/) were written for this preview. Keep live exports,
personal information and game content out of examples and tests. Update the fixture checks
whenever you extend the following subsets.

| Example files | Contents and relationships |
| --- | --- |
| `data.json` | Version dates, areas, systems, findings and rules. A stable rule ID starts with its system prefix. The era covers both endpoints. A rule applies from its added version up to, but excluding, its removed version. |
| `issues.json`, `prs.json` | Reports and proposals connected by number, system prefix and file path. |
| `history.json`, `perf.json` | Example commits, changed files and invented measurements connected by revision. |
| `code-index.json`, `code-files-*.json` | File paths, method names, calls, tests and stat keys. The manifest lists each part by the first 16 lowercase hexadecimal digits of its SHA-256 digest. After editing a part, rename it and update the manifest and preview file list. The reader also accepts a single inline `files` object. |
| `stat-catalogue.json` | Modifier text with matching stat IDs, source items, support findings and review evidence. Row line numbers are zero-based indexes into `lines`. |

The score counts `done` and `verified` once each. A verified example needs a dated
test description. The total also includes `partial`, `differs` and `missing`.
Pointers, skipped or unassessed rules, server systems and custom content do not count.
Only the current version has a score. This preview covers selected examples from each
view. It does not load the full live dataset.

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
LocalExile Archives contributors under the [MIT license](../LICENSE). This includes
the harbour history, activity, code relationships, stat definitions and item text.
All names, events and measurements in these examples are fictional. The browser
uses native web APIs and the same Archives typefaces throughout.

The two Latin variable font files (regular and italic) are the existing Archives
copies of [Literata](https://github.com/googlefonts/literata), copyright 2017
The Literata Project Authors. The [SIL Open Font License 1.1](site/fonts/OFL.txt)
permits bundling and redistribution with its notice. Both fonts are included
unchanged and retain that license.
