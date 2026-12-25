# ratified architecture docs

The architecture of ratified in the 12 [arc42](https://arc42.org) sections, written from the code. Every claim about behaviour cites the code as `ratified:path:line` or `` `ratified:path symbol` ``, pinned to the commit in `archdocs.json`.

Start at [01-introduction-and-goals](01-introduction-and-goals/index.md).

These docs were written and are checked with the [`archdocs`](https://github.com/moiz-imran/fieldkit/tree/main/skills/archdocs) skill from fieldkit. With a fieldkit checkout beside this repo, run from the repo root:

```sh
python3 -I ../fieldkit/skills/archdocs/scripts/archdocs.py check --dir architecture   # structure, links, IDs, secrets and every code citation
python3 -I ../fieldkit/skills/archdocs/scripts/archdocs.py repin --dir architecture   # dry run: citations to move after code changes
python3 -I ../fieldkit/skills/archdocs/scripts/archdocs.py build --dir architecture   # searchable site in architecture/site/
```

The npm package does not ship this folder.
