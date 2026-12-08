# External news RAG: optional HW3 example

This example compares a fixed-candidate FAR-Trans reranker with no news, the most recent eligible news, and news retrieved by TF-IDF. It is a failure-analysis example, not a verified financial-fact system or a claim of better recommendations. See the [HW3 instructions](../far-trans/instructions/homework3.md) for the assignment.

## Setup

Use Python 3.10 or later. Run the commands from `project/far-trans-news-rag`; the code uses the neighboring [starter](../far-trans/README.md) and [LLM baselines](../far-trans-llm/README.md). Help, preparation, and tests use the standard library. Inference alone requires [torch and transformers](../far-trans-llm/requirements.txt).

Download [FAR-Trans](https://researchdata.gla.ac.uk/1658/) separately. Set `FAR_TRANS_DATA` to the extracted directory containing its four CSVs. Download the source news archive separately as well (about 29.6 MB):

```bash
export FAR_TRANS_DATA=/path/to/FAR-Trans
mkdir -p data
curl --fail --location --output data/2021_processed.json.xz \
  https://raw.githubusercontent.com/FelixDrinkall/financial-news-dataset/main/data/2021_processed.json.xz
sha256sum data/2021_processed.json.xz
```

The expected SHA-256 is `674269a27be3f5fde07b89fc04121e324fd1c71b962ba8c16a3ffa13299b6b61`. The CLI checks it before reading the archive. The [source repository](https://github.com/FelixDrinkall/financial-news-dataset) states CC BY-NC-SA 4.0; publisher rights and historical text versions remain unresolved. This example does not redistribute news bodies, transaction data, generated prompts, or model weights.

## Prepare and audit before inference

```bash
for mode in none recent tfidf; do
  python3 news_rag.py \
    --data-dir "$FAR_TRANS_DATA" --news-archive data/2021_processed.json.xz \
    --model Qwen/Qwen3-1.7B --revision 70d244cc86ccca08cf5af4e1e306ecf908b1ad5e \
    --cutoff 2021-06-01 --horizon-days 100 --max-users 6 --candidate-count 20 \
    --evidence-scope market-context --lookback-days 90 --articles 3 --excerpt-chars 600 \
    --mode "$mode" --prepare-only --output-dir "outputs/prepare6_$mode"
done
```

Preparation writes `prompts.jsonl` and `retrieval_manifest.json` without loading a model. Verify that candidate IDs and order match across modes. Audit article titles, URLs, publication and download timestamps, and body excerpts against the source and, where possible, the publisher. **The example archive has known title/body mismatches.** The code does not detect them. If you keep mismatched records, label the run as failure analysis rather than verified grounding. Keep generated prompts and per-user outputs local.

The default `market-context` scope does not require a direct link to a candidate company. Exact issuer links are reported separately from lexical relevance. Publication and download timestamps must precede the cutoff; known modification times must too. Missing modification times are counted, not treated as proof that the text version was historically available. Future purchases are not used in retrieval or prompting.

## Run one user per mode after the audit

Repeat the command with `--max-users 1`, omit `--prepare-only`, add `--device cuda --on-invalid error`, and use fresh output paths such as `outputs/real1_$mode`. The pinned model must already be cached unless you explicitly pass `--allow-download`. No API credentials are needed.

The original one-user teaching run produced three valid rankings but had no eligible test purchases for that user. It did not establish a ranking gain. The 100-day window is for this demonstration only, not the official test or the default HW2 development window.

## Offline checks

```bash
python3 news_rag.py --help
python3 -m unittest discover -s . -p 'test_news_rag.py' -v
```
