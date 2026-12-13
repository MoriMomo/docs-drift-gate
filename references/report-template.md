# Docs check: PASS or FAIL

Compared `<scope: changes since v1.2.0, or the whole repo>`: `<N>` exports, `<M>` flags and `<K>` subcommands against `<D>` doc files.

| Finding | Where | What I did |
| :--- | :--- | :--- |
| `export_report` was undocumented | `README.md:42` | Added an API entry |
| `old_helper` was renamed to `parse_config` | `docs/api.md:10` | Updated the name |
| `--cov` belongs to pytest | `README.md:88` | False alarm, left as is |

**Not checked:** `<anything from notes[] or the scanner's limits that matters here, or leave this line out>`

Final run: `<the command>` exited `<code>`.
