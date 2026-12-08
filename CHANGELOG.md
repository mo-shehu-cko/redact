# Changelog

## 8 Dec 2026

- A PDF cut short (a broken upload or download) is read up to where it stops, and `skipped_parts` says so: "p. 3 to 5", "not read: the file ends early, after p. 2". It's rebuilt from the objects that survived, including those in object streams, with a new catalog when the cut took it. A file cut before its first page, or an encrypted one, still can't be read.
- An Excel date cell is read as text in the cell's own number format ("14/03/1985", "14 March 1985", "19850314"), so the date-of-birth rules see it. A date cell after a date-of-birth label in its row ("Date of birth", "DOB:", "Birth date", "Geburtsdatum") is hidden as [DOB], as is a date cell below a date-of-birth header in its column ("Date of birth (DD/MM/YYYY)"), and so is the same date written that way anywhere else in the case. After a date-of-birth cue, a date of birth also counts written as YYYYMMDD, DDMMYYYY, or DD MM YYYY; eight digits count only after a cue or in a date-of-birth column, and only with a month and day that can be. Labels made before this still fit: they move to the segments they belonged to.
- A public body's acronym after a title is a person's name and is hidden with the title ("Ms MAS", "Dr PRA"). A name the model runs into brackets stops at the opening bracket: "Kemi Okafor (MAS)" gives "[PERSON-1] (MAS)", and a capitalised name in the brackets is the same person ("[PERSON-1] ([PERSON-1])").
- A job title the name model takes into a name stays readable ("The Account Manager [PERSON-1]"); a title word that's also a first name stays part of the name ("Grace Partner Okafor" is hidden whole). Every organisation or company word at the end of a model name stays ("[PERSON-1] Holdings Group"), and a capitalised phrase ending in a plural company word (Holdings, Technologies, Solutions, Systems, Ventures, Partners, Labs, Enterprises, Industries, Payments) is a company, as one ending in Group already was, so an unknown one stays readable.
- MAS (Monetary Authority of Singapore) stays readable when written in capitals. "Mas" in a name or as an ordinary word is treated like any other word.
- The labelling page, the scoring script, and the reviewer zip are in `tools/recall`, importing `redact`.
- Renamed from oe-redact to redact: install `redact`, import `redact`. `oe_redact` still imports as the same modules, and `python -m oe_redact.ner setup` still runs, until PACT and PATH switch.

## 7 Dec 2026

- UTF-16 read from NUL bytes alone, with no byte order mark, is refused when it decodes to control characters: binary with a NUL in every other place.
- Text files in UTF-16 or UTF-32 (by the byte order mark, or NUL bytes when there's none) and in Windows-1252 are read, never with a replaced byte; text in none of those is skipped with its reason. A zip member's path has "." and ".." resolved before the hidden-file check, and every hidden or macOS copy file is listed in the skipped parts. A FIFO, device, or folder is skipped as "not a regular file" whatever its name, before it's opened.
- A name the model tags as a person before an organisation word is a body only when the words before it are places, bodies, team, or company words: "Rose Council" hides Rose, "London Council" stays.
- A role the model tags as a person stays when an article leads it ("The BSA Officer", "Your Account Manager"). A name is never matched across a tab, so a row keeps its cells ("[PERSON-1]\t[PERSON-1]").
- A name the model tags as a person that ends in an organisation word ("Kemi Okafor FIU", "Ada Agency") is a person beside a body: the name is hidden and the word stays. It's a body only when the words before it are no one's name ("Italian FIU", "Payments Team").
- A phrase led by "The", "Our", or "Your" is a role or body only when its other words are a role, a team, or a body ("The BSA Officer", "Our Compliance Team"); an article the model takes into a name is dropped from it, so "The Kemi Okafor case" hides the name. A tab is a cell edge for a name word alone, as a line edge is ("Price\tGrace").
- A public body known by a short acronym ("PRA", "UN", "ICO") is kept only when written in capitals, and never when it's part of a longer name the model tags as a person: "Pra Okafor", "Kemi Un", and "PRA OKAFOR" are hidden whole, while "the PRA" stays.
- More public bodies stay readable and are never a person: every regulator in Mo's Golden Set labels (TRACFIN, ACPR, OFSI, NACHA, MHRA, the Gambling Commission, Deutscher Reisesicherungsfonds, Unità di Informazione Finanziaria, Direction Générale du Trésor, and others), plus MGA, PRA, ICO, the Financial Ombudsman Service, EBA, and ECB (Mo, 7 Dec). A name ending in FIU is a body ("Italian FIU"). `oe_redact.PUBLIC_NAMES` (public bodies, card schemes, and Checkout) and `oe_redact.PUBLIC_ENDINGS` are exported for apps that keep their own phrase lists.
- One to three capitalised words between two parts of one person's name are their middle names and go with them as one token ("Grace Kemi Okafor" with "Grace Okafor" known gave "[PERSON-1] Kemi [PERSON-1]") A kept name or public body between them never joins ("Okafor FCA Okafor").
- A word of a person's name that is also an ordinary word ("Price" of "Grace Price") is hidden when it stands alone on its line, as in a heading, a table cell, or a signature. Before, a line start counted as a sentence start, so it stayed readable there and the read-back didn't flag it. A word opening a sentence of other words ("Price list attached") still stays.
- A listed person's first name that is also a month ("May", "June") is replaced, except after a date word ("in", "by", "since") or before a number. A listed first name at the start of a sentence before an article or determiner ("Mark the box") or, for a modal such as "Will" or "May", before another name ("Will Mark sign?") reads as a verb and stays. Before an initial or another part of a name it is still the name ("Grace O.", "May B.", "Mark Hunter").
- A listed person's surname that is also a word ("Hunter" of "Will Hunter") is replaced on its own too. Their first name at the start of a sentence stays when a pronoun, "be", or "not" follows, as a verb ("Will you sign?"). More titles with a full stop stay in a name ("Rev.", "Hon.", "Capt.", "Mme.", "Jnr.").
- A person the caller lists beats a keep: their name, each part of it, and any kept phrase holding the whole name are redacted in that case (keep "Brixa" with "Tunde Brixa" listed left "Brixa" readable, and keep "Tunde Brixa" doubled the token). A listed person's first name that is also a word ("Grace") is replaced at the start of a sentence too.
- A name the model runs across the end of a sentence ("Kemi Zorbalek. Science teams ...") stops at the full stop, so the next sentence's first word isn't made part of a person and replaced everywhere ("Sift Science" was redacted 31 times). Initials and titles with a full stop ("J. Smith", "Dr. Banerjee") stay in the name.
- The judge is also asked before a phrase joins a person by a shared word.
- `Redactor(judge="strands")` asks Strands Decider about uncertain names. A detected phrase it calls a regulator, institution, provider, or currency at 0.5 or above stays readable ("Goldman Sachs"), and a leftover phrase it calls a person at 0.8 or above is redacted. Off by default.
- A phrase led by "The", "Our", or "Your" isn't taken for a person ("The BSA Officer" under a sign-off, "Our Compliance Team"). Before, the line after "Sincerely," was redacted as [PERSON] whatever it said.

## 4 Dec 2026

- A name the model tags as an organisation is still redacted. An organisation right after a person ("Kemi" then "Arvelo") joins that name. One of two to four capitalised words, none of them ordinary, company, team, place, legal, or kept words, and with no legal ending after it, is taken for a person ("Kemi Arvelo is the MLRO", which was left readable before). Organisations named with an ordinary or company word ("Northwind Traders", "Fabrikam Bank") still read as they are.
- A name with a lower-case particle ("Maria de Souza", "Pieter van der Berg", "Ana dos Santos") is replaced whole; before, the first name and the particle could stay readable ("Maria de [PERSON-1]").
- A single word the model tags as an organisation more often than as a person, across the case, stays readable. A payment firm's own policy names it a hundred times as a firm and once as a person, and every copy was replaced as [PERSON].
- A coin or token followed by its ticker ("Shiba Inu (SHIB)") stays readable. The ticker must be three or more capitals spelled from the name's letters, so "Kemi Arvelo (MLRO)", initials, and a user name like "(GMENSAH)" are still redacted.
- A file with no extension is read as text when it's plain UTF-8 text of 1 MB or less, so it's redacted and can be labelled; before, it was skipped.
- New label type: Currency or token, a name to keep.
- Runs are traced through TraceAct when the app sets it up: `redact.text` and `redact.document`, with counts, the rule behind each person placeholder, and how often each rule kept or skipped a name. A trace holds no input text, file name, or source.

## 3 Dec 2026

- Regulators, financial intelligence units, sanctions bodies, and standard setters stay readable: FINTRAC, HMT, OFSI, the NCA, FinCEN, FATF, TRACFIN, AMF, OECD, JMLSG, and others, plus the BSA (Bank Secrecy Act), by acronym and long name. A name made only of kept names ("HMT/OFSI") is never taken for a person, whichever rule found it, and a "task force" or "police force" is an organisation ("Force" alone is a surname). Acronyms that are also names or ordinary words (MAS, SEC, ESMA, IRS) are kept only by their long names. A name-model hit inside a public body written out ("Task Force" of "Financial Action Task Force", across a line break too) is never a person.

- A spreadsheet notes which segments come from a hidden sheet (`Document.hidden_sheet`, `FileText.hidden`). They're still read and redacted; only the labelling page uses the note.

## 2 Dec 2026

- A TIFF is sized by its largest page, walking every directory (up to 50; more, or a loop, isn't read). Tesseract's memory cap is set by `ulimit -v` in a fixed /bin/sh wrapper instead of `preexec_fn`, which isn't safe in a server with threads.
- OCR hardening: one slow scanned page loses only itself; pages not read (time, or over the page cap) are listed in `skipped_parts`; a zip's images share one OCR deadline; a GIF's first frame and a TIFF's first directory are sized too, and an image whose size can't be read isn't decoded; Tesseract runs under a 3 GB address-space limit where the system enforces it.
- Three label types for names to keep as they are: Regulator, Bank or financial institution, and Service provider (`labels.KEEP`). Scoring counts a redaction on one as over-redaction, never as a find.
- OCR limits for crafted files: an image over 50 megapixels by its header (PNG, GIF, BMP, JPEG, WebP) isn't read; a scanned page that would pass 50 megapixels at 300 DPI is drawn smaller; one PDF's scans get 10 minutes in all, and pages past that aren't read. Tesseract is looked for in its fixed places before PATH.
- A PDF line-end hyphen one character after another one no longer leaves its U+FFFE mark in the text ("in-/t-/er" reads "inter").
- Images (PNG, JPEG, TIFF, BMP, GIF, WebP) and PDF pages with no text layer are read with OCR: Tesseract 5.5 with English, French, Spanish, Portuguese, and German (tessdata_fast), on one thread so a scan reads the same every time. A scanned page's location is "p. N, scanned". Up to 100 scanned pages a PDF, 50 MB an image, 120 s a page. Without Tesseract installed, reading an image or a scan raises `OcrMissing` (an ImportError), so the run fails instead of skipping the file.
- A word that a PDF breaks with a hyphen at a line end is joined again when both halves are lower case ("Kestrel-" and "moor" read as "Kestrelmoor"); otherwise the hyphen stays ("UK-origin"). A hyphen that's part of a name stays.
- A zip's limits (500 files, 200 MB) are for the whole archive, zips inside it included, so nesting can't multiply them. A damaged file in a zip is listed in `skipped_parts` and the rest of the zip is still read.
- A handle in a link goes with the link as [URL]. A handle is hidden whole, however long, and needs a letter: "@3pm", "@100", and "@2026" are kept.
- PDFs are read with pdfium. pypdf read PDFs that place each word on its own, as Google Docs writes them, one word per line, which split names across lines. Ligatures such as "ﬁ" now read as letters. The text of most PDFs changes, so labels made on a PDF before this need making again.

- A social media handle (@name) is hidden as [HANDLE]. An email address, and an @ before a space, are left to the email rule or kept.
- New label type `url` (Website or handle) in `oe_redact.labels.TYPES`, for websites, domains, and handles.
- Zip archives are read file by file with the same readers, zips inside a zip included (two levels). Each segment's location starts with the file's path in the archive. Encrypted, oversized, and unreadable files are listed in `Document.skipped_parts`. Limits: 500 files, 50 MB a file, and 200 MB in all.

## 29 Nov 2026

- A spreadsheet cell formatted as a date but holding a number too large for a date (often a phone or account number) is read as that number. It used to read as "#VALUE!", so the number never reached the redactor or the model; it now reaches the redactor like any other cell. In the same row, later cells' question text (`Segment.label`) includes the number. `Document.numbers_from_dates` lists the segments this changes.
- `files.read_bytes(name, data)` reads a file held in memory, such as an upload, with the same readers as `files.read`, which now calls it.
- Plain-text files decode as UTF-8 in every locale, with line endings made "\n", as `Path.read_text` gives on a Mac.
- openpyxl's warning for such a cell, and pypdf's note that it skipped a cross-reference pointing at the wrong place, no longer print. Every other pypdf message still reaches the app's logs.
- New `oe_redact.labels`: reading a file for labelling (`read_for_labels`), the text hash, label types, label checks, and the label record and export format for recall labelling, shared by the labelling page on a Mac, PACT's /labelling page, and the scoring script.
