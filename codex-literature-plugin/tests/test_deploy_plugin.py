import importlib.util
import json
from pathlib import Path

BASE=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('literature_plugin_manager',BASE/'manager.py')
manager=importlib.util.module_from_spec(spec)
spec.loader.exec_module(manager)


def test_portable_marketplace(tmp_path):
    root=(tmp_path/'实验 目录').resolve()
    root.mkdir()
    stage,changed=manager.materialize(root)
    assert changed and not manager.materialize(root)[1]
    entry=manager.read(stage/manager.FOLDER/'.mcp.json')['mcpServers']['local-literature']
    assert Path(entry['command'])==root/'.venv/Scripts/python.exe'
    assert entry['env']['LITERATURE_LIBRARY_ROOT']==str(root)
    assert entry['cwd']=='.' and entry['args'][-1]=='./server/main.py'
    assert len(manager.TOOLS)==9
    manifest=manager.read(stage/manager.MARKET_FILE)
    assert manifest['plugins'][0]['name']==manager.PLUGIN
    for name in manager.FILES:
        assert (BASE/manager.FOLDER/name).read_bytes()==(stage/manager.FOLDER/name).read_bytes()
    assert not (BASE/manager.FOLDER/'.mcp.json').exists()


def test_missing_codex_does_not_change_config(monkeypatch):
    monkeypatch.setattr(manager,'find_codex',lambda:'')
    result=manager.manage(True)
    assert result['ready'] is False and "Codex" in result['message']


def test_existing_different_marketplace_is_not_overwritten(tmp_path,monkeypatch):
    monkeypatch.setattr(manager,'ROOT',tmp_path)
    (tmp_path/'.state').mkdir()
    (tmp_path/'.state/literature.sqlite3').touch()
    monkeypatch.setattr(manager,'find_codex',lambda:'codex.exe')
    monkeypatch.setattr(manager,'cli',lambda *a:{'marketplaces':[{'name':manager.MARKET,'root':str(tmp_path/'old')}]})
    import pytest
    with pytest.raises(RuntimeError,match="different"):
        manager.manage(True)
    assert not (tmp_path/'.state/codex-marketplace').exists()
