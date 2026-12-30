# Third-party components

- The included local-literature extension uses the MCP Python SDK and mcp-types 2.3.0 (MIT). Both are installed from requirements.lock.txt with their upstream licenses. The Codex client and user credentials are not distributed.

- Cytoscape.js 3.33.1, MIT license. Locally vendored from https://unpkg.com/cytoscape@3.33.1/dist/cytoscape.min.js ; project https://github.com/cytoscape/cytoscape.js . Copyright notice retained in distributed JavaScript.
- ScanSci PDF 1.18.0, Apache-2.0. Installed as a dependency; concrete modules audited by content hash. Source https://github.com/Rimagination/scansci-pdf .
- Other Python dependencies remain separate installed packages with their original licenses; versions recorded in requirements.lock.txt.
- Downloaded scholarly PDFs retain their own publishers' licenses. They are not relicensed by this program; provenance and local file hashes are saved separately.
- PDF.js / pdfjs-dist 6.4.299, Apache-2.0. Vendored from the npm distribution; original license is retained in `web/vendor/pdfjs/LICENSE`. Source: https://github.com/mozilla/pdf.js .
- pywebview 6.2.1 and Argos Translate 1.11.0 are installed desktop/translation dependencies. Their original package licenses remain installed. Argos language packages retain their supplied metadata; the application does not relicense model assets. Exact installed versions are recorded in `requirements-reader.lock.txt`.
