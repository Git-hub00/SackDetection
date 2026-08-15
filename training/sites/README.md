# Site bring-up records

One directory per camera installation that has been through
`training/site_dataset.py`. Each holds the two files that cannot be regenerated
from the source footage:

| File | What it is |
|---|---|
| `decisions.json` | Which proposed tracks a reviewer accepted as sacks, who reviewed them, and whether the review counts as verification |
| `dataset.json` | The manifest of what `build` produced from those decisions — frame counts, box counts, split sizes, label provenance |

Everything else — extracted frames, review contact sheets, the YOLO dataset,
checkpoints — lives under `work/` and is gitignored. Re-running
`propose` + `build` against the same clip with the same `decisions.json`
reproduces it.

## Why the decisions are worth committing

They are the only human judgement in the chain. The proposal heuristic is
deterministic and the dataset builder is deterministic; the accept/reject list is
where a person decided what a sack is at this site. Losing it means re-reviewing
from scratch, and — worse — means nobody can later check *what* was accepted when
a model trained on it turns out to be wrong.

`reviewed_by` and `verified` are part of that record on purpose. A dataset whose
tracks were accepted by an agent skimming contact sheets is not the same evidence
as one an operator checked box by box, and `training/evaluate.py` treats them
differently: only `label_provenance: human-verified` can certify NFR-204.

## Running a new site

```bash
python3 training/site_dataset.py propose --video <clip.mp4> --out work/site-<name>
# look at work/site-<name>/review/*.png, then write decisions.json
python3 training/site_dataset.py build --out work/site-<name>
python3 training/site_dataset.py mix \
    --site work/site-<name>/dataset --out work/site-<name>/mixed.yaml
python3 training/finetune.py \
    --data work/site-<name>/mixed.yaml \
    --weights training/artifacts/best.pt --lr0 0.002 --epochs 14 \
    --name sack-detector-<name> --out work/site-<name>/best.pt
python3 training/evaluate.py \
    --weights work/site-<name>/best.pt --data work/site-<name>/mixed.yaml --split test
cp work/site-<name>/{decisions,dataset}.json training/sites/<name>/
```

The `mix` step is not optional. A site clip labels sacks and nothing else, so
training on it alone teaches the model that the `vehicle` class does not exist —
which breaks FS-306's vehicle-derived counting region at every other camera.
