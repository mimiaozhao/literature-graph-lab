"""Build the portable source release from an allowlist of distributable files."""
import argparse
from pathlib import Path
import zipfile

ROOT = Path(__file__).resolve().parents[1]
FILES = ['AGENTS.md', 'THIRD_PARTY_NOTICES.md', '.gitignore', 'pyproject.toml',
         'setup.ps1', 'setup-reader.ps1', 'start-reader.cmd', 'start-reader.ps1',
         'start-library.ps1', 'start-library.cmd', 'stop.ps1', 'deploy.ps1', 'requirements.lock.txt',
         'requirements-reader.lock.txt', 'config.example.json', 'scripts/build_release.py',
         'tests/test_zotero_selection.py', 'tests/test_zotero_import.py',
         'tests/test_zotero_client.py', 'tests/test_first_use.py', 'tests/test_browser_options.py',
         'tests/test_repository_download.py', 'tests/test_book_expansion.py',
         'tests/test_sciencedirect_handoff.py', 'tests/test_sciencedirect_verification.cjs',
         'tests/test_open_version_recovery.py', 'tests/test_public_pdf.py', 'tests/test_expansion_results.py',
         'tests/test_failed_recheck.py', 'tests/test_openaire.py', 'tests/test_institution_browser.cjs',
         'tests/test_expansion_access_ui.mjs', 'tests/test_archive_check.py', 'tests/test_history_download.py',
         'tests/test_history_recheck.py', 'tests/test_arxiv_pdf_identity.py', 'tests/test_arxiv_editions.py',
         'tests/test_osti_metadata.py', 'tests/test_history_followup.py']
PLUGIN = 'codex-literature-plugin/'
FILES.extend(PLUGIN + name for name in (
    'README.md','manager.py','install.ps1','.agents/plugins/marketplace.json',
    'plugins/local-literature/.codex-plugin/plugin.json',
    'plugins/local-literature/skills/search-local-literature/SKILL.md',
    'plugins/local-literature/skills/search-local-literature/agents/openai.yaml',
    'plugins/local-literature/server/main.py','plugins/local-literature/server/library.py',
    'plugins/local-literature/server/trace_client.py','plugins/local-literature/server/semantic_worker.py',
    'tests/test_library.py','tests/test_deploy_plugin.py',
))
PATTERNS = {
    'litgraph': ['**/*.py', '*.cjs', '*.json', 'vendor/**/*'],
    'litreading': ['**/*.py', 'requirements.txt'],
    'litreader': ['**/*.py', '**/*.json', 'dualrag/vendor/LICENSE'],
    'review_writing': ['**/*.py'],
    'web': ['*.js','*.css','*.html','reader/*.js','reader/*.json','reader/*.html','reader/*.css',
            'vendor/cytoscape.min.js', 'vendor/pdfjs/LICENSE', 'vendor/pdfjs/pdf*.mjs',
            'vendor/pdfjs/web/pdf_viewer.css','vendor/pdfjs/web/pdf_viewer.mjs',
            'vendor/pdfjs/web/images/*','vendor/pdfjs/cmaps/*','vendor/pdfjs/wasm/*',
            'vendor/pdfjs/standard_fonts/*'],
}


def build(output):
    paths = {ROOT / name for name in FILES}
    for directory, patterns in PATTERNS.items():
        for pattern in patterns:
            paths.update(p for p in (ROOT / directory).glob(pattern) if p.is_file())
    output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output, 'w', zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        archive.write(ROOT/'AGENTS.md', 'README.md')
        for path in sorted(paths):
            if path.is_symlink() or not path.resolve().is_relative_to(ROOT):
                raise ValueError(f'Unexpected link: {path}')
            archive.write(path, path.relative_to(ROOT))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('output', type=Path)
    build(parser.parse_args().output)

