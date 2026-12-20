# Cyber risk disclosure and business impact in Form 10-K filings

Code, prompts, and aggregate results for an exploratory analysis of cyber risk disclosures and concrete business impacts in SEC Form 10-K filings (Items 1A / 1C), before and after the 2023 SEC cybersecurity disclosure rule and before and after disclosed cyber incidents (Form 8-K).
Supplementary material for SCIS 2027.

Related talk (IISEC, 2026-12-16): 開示文書におけるサイバーリスク記述と事業影響の探索的分析 / *An Exploratory Analysis of Cyber Risk Disclosures and Business Impacts in Form 10-K Filings*.

## What is included

| Path | Content |
|---|---|
| `pipelines/01_sections/` | Extraction of Item 1 / 1A / 1C from raw 10-K HTML |
| `pipelines/02_evidence/` | Florackis et al. (2023) direct-description rules (D01–D06) applied to sentences |
| `pipelines/07_ay_metrics/` | Text characteristics (volume, specificity, readability, boilerplate, stickiness, relevance), after Aikawa & Yoshida (2026) |
| `pipelines/05_risk_impact/` | Form 8-K retrieval; LLM relation extraction (`relation_extract.py`) |
| `pipelines/08_incident_extension/` | Incident before/after comparison (difference-in-differences), LLM comparison, appendix tables |
| `prompts/05_risk_impact/system_prompt_relation_annotator_v1.md` | System prompt used for the LLM relation extraction |
| `reference/taxonomies/florackis/` | Dictionary rules (from Appendix A of Florackis et al. 2023) |
| `results/`, `experiments/runs/` | Aggregate outputs (summary tables; no filing text) |
| `docs/RINKO_20261216_manifest.md` | Map from each reported result to its script, prompt, and output (Japanese) |

## What is not included

Raw 10-K/8-K filings and extracted section text (obtainable from SEC EDGAR), per-sentence match files, raw LLM responses, third-party data files, and unpublished manuscripts. `config.yaml` has a placeholder for the Google Sheet ID used by the optional Sheet export scripts.

## LLM settings

`claude -p` (Claude Code CLI), model `claude-sonnet-5-5`, effort `medium`; input chunks of up to 1,500 words with about 150 words of context on each side; outputs are verified against the input text. See the prompt file and `pipelines/05_risk_impact/relation_extract.yaml`.

## Notes

- Exploratory analysis; results are not causal estimates. The validity of the LLM extraction has not been verified against human adjudication.
- Paths in the scripts follow the original working layout (`form10k_sections/...`); see `config.yaml`.
- License: MIT (see `LICENSE`). The Florackis et al. (2023) dictionary rules follow Appendix A of that paper; SEC filings are public documents from EDGAR.
