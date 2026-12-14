# KNOWRAG

KNOWRAG evaluates retrieval and generation strategies for question answering over knowledge graphs. It compares an LLM-only baseline, retrieval without refinement, and iterative refinement. The implementation separates question reformulation (A), graph retrieval (B), evidence checking and retrieval refinement (C), and answer generation (D). The repository also includes the KAPING and StructGPT comparison implementations used in the experiments.

**All KITI benchmark files in this repository are sanitized versions prepared for public release.** They include sanitized graph-building inputs, questions, and reference answers. Published KITI result files are numerical artifacts from the reported experiments. A new run on the sanitized release may produce different results.

## Benchmark files

| Path | Contents |
| --- | --- |
| [`data/IRN/WC2014.ammend.1.txt`](data/IRN/WC2014.ammend.1.txt) | IRN triples for the 2014 FIFA World Cup knowledge graph. |
| [`data/IRN/questionsIRN.txt`](data/IRN/questionsIRN.txt) | The 200 IRN questions and references included in this release. |
| [`data/KITI/DeviceManufacturers.v3.csv`](data/KITI/DeviceManufacturers.v3.csv) and [`data/KITI/manufacturers.csv`](data/KITI/manufacturers.csv) | Sanitized KITI organization and device or service catalogs used to build the graph. |
| [`data/KITI/kiticontent.csv`](data/KITI/kiticontent.csv) | Additional sanitized KITI graph content in CSV format. |
| [`data/KITI/TTTWiki.4.txt`](data/KITI/TTTWiki.4.txt) | Sanitized KITI text records for the wiki loader. |
| [`data/KITI/dictionary.txt`](data/KITI/dictionary.txt) | Dictionary used by the loaders for the sanitized KITI catalogs. |
| [`data/KITI/questions.KITI.literal.2.txt`](data/KITI/questions.KITI.literal.2.txt) | Sanitized KITI questions and references for literal-answer evaluation, with 103 questions. |
| [`data/KITI/questionsKITI.2.txt`](data/KITI/questionsKITI.2.txt) | Sanitized KITI questions and references for free-text evaluation, with 102 questions. One question from the literal benchmark could not be adapted to this format. |
| [`rag/common/`](rag/common/) | Experiment-facing copies of the IRN and sanitized KITI question files. |

## Code

| Path | Role |
| --- | --- |
| [`code/RAGAskQuestions.py`](code/RAGAskQuestions.py) | Runs a question file or a single question using an experiment configuration. |
| [`code/GordopiloDialog.py`](code/GordopiloDialog.py) | Implements the KNOWRAG pipeline, including embedding-based retrieval and iterative refinement. |
| [`code/KapingDialog.py`](code/KapingDialog.py) and [`code/StructGPTDialog.py`](code/StructGPTDialog.py) | Implement the KAPING and StructGPT comparison variants in this repository. |
| [`code/KGIoTDriverNeo4j.py`](code/KGIoTDriverNeo4j.py), [`code/KGIRNLoader.py`](code/KGIRNLoader.py), [`code/KGIoTLoader.py`](code/KGIoTLoader.py), [`code/KGCSVLoader.py`](code/KGCSVLoader.py), and [`code/KGWikiLoader.py`](code/KGWikiLoader.py) | Access Neo4j and load graph inputs for IRN and the sanitized KITI release. |
| [`code/RAGRateAnswersLiteral.py`](code/RAGRateAnswersLiteral.py) and [`code/RAGRateAnswers.py`](code/RAGRateAnswers.py) | Score saved answers. The literal evaluator matches normalized answers against references offline. The free-text evaluator calls an LLM judge. |
| [`code/RAGGenerateLatexData.py`](code/RAGGenerateLatexData.py), [`code/RAGStatisticalAnalysis.py`](code/RAGStatisticalAnalysis.py), [`code/RAGBootstrapIntervals.py`](code/RAGBootstrapIntervals.py), and [`code/RAGModuleAnalysis.py`](code/RAGModuleAnalysis.py) | Produce manuscript tables and figures, statistical contrasts, confidence intervals, and component-level analyses from saved results. |

## Configurations and results

- [`rag/`](rag/) contains the experiment configurations. The `F000`–`F514` series cover literal-answer experiments and the `F600`–`F714` series cover free-text experiments. The `K` series contains the comparison configurations. [`rag/BaseConfigExploration/`](rag/BaseConfigExploration/) contains exploratory configurations.
- [`rag/experimentResults/`](rag/experimentResults/) contains consolidated literal and free-text results, graph statistics, and IRN exploratory results.
- [`article/latex-latest/`](article/latex-latest/) contains generated LaTeX tables and macros, plots, per-component summaries, Friedman and Wilcoxon outputs, and bootstrap summaries.

## Using the release

Start with the included result files to inspect the reported numbers. New runs require a Neo4j instance, the Python dependencies for the chosen scripts, and credentials for the configured model and embedding providers. Use the IRN inputs or the sanitized KITI inputs to build a separate experiment graph. The original loader shell scripts include a database-clearing step. Use them only against a disposable database.

The configuration files are historical snapshots and may refer to local paths. For a new run, copy the configuration you need and point its question and output paths at your local setup. The manuscript [YAML configuration](article/latex-latest/config.yaml) also retains references to the original experiment directory layout. Some analyses require archived per-run observations beyond the consolidated results in this checkout.

## License

The KNOWRAG software is licensed under the [GNU General Public License, version 3](LICENSE). Benchmark datasets and third-party materials remain subject to their own terms. The [IRN benchmark](https://github.com/zmtkeke/IRN) comes from an upstream project. The KITI files in this repository are sanitized versions prepared for public release.

The [sanitized KITI dataset](data/KITI/LICENSE.md) is released under CC BY 4.0.