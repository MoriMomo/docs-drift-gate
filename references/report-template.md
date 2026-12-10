# Release Readiness & Docs-Drift Verdict

**Gate Status:** `PASS` / `FAIL`  
**Scope:** `<repo>` (scanned `<N>` exports, `<M>` CLI flags across `<K>` doc files)

## Drift Findings

| Category | Token | Location | Resolution |
| :--- | :--- | :--- | :--- |
| `missing_from_docs` | `symbol_name` | `pkg/__init__.py` | Added API entry in `README.md` |
| `stale_in_docs` | `old_symbol` | `README.md` | Removed stale reference |
| `cli_flag_missing` | `--strict` | `pkg/cli.py` | Documented flag and default behavior |
| `cli_flag_stale` | `--legacy` | `README.md` | Removed or marked with ignore comment |

## Verification Gate

```text
python3 scripts/verify_patch.py --repo .
-> gate: PASS (remaining_drift: 0)
```
