# Sortilegio

## Convertire un PDF scansionato in Markdown

[`scripts/pdf_to_markdown.py`](./scripts/pdf_to_markdown.py) trasforma la
scansione di un librogame in un file Markdown con riferimenti incrociati
(«vai al 42» → `[42](#42)`) e illustrazioni ritagliate, raddrizzate e, per le
doppie pagine, ricucite. Richiede Python 3.10+, [Tesseract](https://github.com/UB-Mannheim/tesseract/wiki)
con i dati `ita` e le dipendenze in `scripts/requirements.txt`.

```sh
pip install -r scripts/requirements.txt
python scripts/pdf_to_markdown.py "references/libro.pdf"   # ~4 minuti per 260 pagine
```

L'output va in `references/md/<nome>/` (ignorata da git per via del copyright):
il file `.md`, la cartella `images/` e `report.md`, che elenca avvisi,
paragrafi mancanti e ogni operazione di ritaglio/allineamento applicata alle
immagini, con fogli di contatto per il controllo visivo. I dadi a fondo
pagina vengono scartati. Opzioni utili: `--pages 28-45`, `--skip-ornaments`,
`--reuse-ocr` (riusa l'OCR già calcolato) e `--debug`.