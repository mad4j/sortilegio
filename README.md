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

L'output va in `references/md/<nome>/`:
il file `.md`, la cartella `images/` e `report.md`, che elenca avvisi,
paragrafi mancanti e ogni operazione di ritaglio/allineamento applicata alle
immagini, con fogli di contatto per il controllo visivo. I dadi a fondo
pagina vengono conservati come immagini. Opzioni utili: `--pages 28-45`,
`--skip-ornaments`, `--reuse-ocr` (riusa l'OCR e le immagini già calcolati,
senza richiedere Tesseract) e `--debug`.

## Creare il progetto mdBook

[`scripts/markdown_to_mdbook.py`](./scripts/markdown_to_mdbook.py) divide il
Markdown completo in **Regole e indice**, **Avventura** e **Libro della magia**.
Tutti i paragrafi numerati restano nello stesso capitolo; i link verso altri
capitoli vengono aggiornati. Il generatore verifica le destinazioni dei link,
copia le immagini referenziate e include un riquadro richiudibile per 1d6 e 2d6.

Da PowerShell, con [mdBook](https://rust-lang.github.io/mdBook/guide/installation.html)
disponibile nel `PATH` per la build e l'anteprima:

```powershell
$markdown = 'references\md\<nome>\<nome>.md'
$book = 'references\mdbook'
python scripts\markdown_to_mdbook.py $markdown --out $book
mdbook serve $book --open
```

Senza `--out` il progetto viene creato accanto al Markdown, in `<nome>-mdbook`.
La cartella di destinazione non deve esistere. Per generare l'HTML statico usa
`mdbook build $book`. Non aggiungere a Git né pubblicare sorgenti e HTML del libro
se non hai i diritti necessari; un percorso sotto `references` non è protetto
se la regola `/references/` è commentata nel `.gitignore`.