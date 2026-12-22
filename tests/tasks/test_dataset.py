"""Dataset directory access."""
import json
from pathlib import Path

import pytest

from tests.conftest import card_fields, make_card, write_data_root
from duplexcua.api import CardError
from duplexcua.tasks import DATA_ENV, Dataset, DatasetError, data_root
from duplexcua.tasks.dataset import DEFAULT_DATA_ROOT

CARDS = [make_card("control"), make_card("append"), make_card("control", task_id="notes-02")]


def write_cards(root, language, *fields, suite="web"):
    path = root / "tasks" / suite / f"{language}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(f) + "\n" for f in fields))
    return path


def test_data_root_argument_beats_environment_beats_default(tmp_path, monkeypatch):
    monkeypatch.setenv(DATA_ENV, str(tmp_path / "from-env"))
    assert data_root(tmp_path / "from-argument") == tmp_path / "from-argument"
    assert data_root() == tmp_path / "from-env"
    assert Dataset(tmp_path / "from-argument").root == tmp_path / "from-argument"
    assert Dataset().root == tmp_path / "from-env"
    monkeypatch.delenv(DATA_ENV)
    assert data_root() == Path(DEFAULT_DATA_ROOT).expanduser()
    assert "~" not in str(data_root())
    monkeypatch.setenv(DATA_ENV, "")
    assert data_root() == Path(DEFAULT_DATA_ROOT).expanduser()


def test_data_root_expands_the_home_directory():
    assert data_root("~/some-data") == Path.home() / "some-data"


def test_cards_by_language_in_file_order(tmp_path):
    root = write_data_root(tmp_path, CARDS)
    write_cards(root, "zh", card_fields("control", task_id="notes-09", language="zh"))
    dataset = Dataset(root)
    english = dataset.cards("web", "en")
    assert list(english) == ["notes-01-control", "notes-01-A-append", "notes-02-control"]
    assert english["notes-01-A-append"] == CARDS[1]
    assert list(dataset.cards("web", "zh")) == ["notes-09-control"]
    assert dataset.cards("web", "en") is english
    assert dataset.card("web", "en", "notes-02-control").control_id == "notes-02-control"


def test_blank_lines_are_skipped(tmp_path):
    path = write_cards(tmp_path, "en", card_fields("control"))
    path.write_text("\n" + path.read_text() + "\n   \n")
    assert list(Dataset(tmp_path).cards("web", "en")) == ["notes-01-control"]


def test_unknown_item(tmp_path):
    dataset = Dataset(write_data_root(tmp_path, CARDS))
    with pytest.raises(DatasetError, match="unknown web/en item 'notes-77-control'"):
        dataset.card("web", "en", "notes-77-control")


def test_duplicate_item(tmp_path):
    write_cards(tmp_path, "en", card_fields("control"), card_fields("control"))
    with pytest.raises(DatasetError, match="duplicate item notes-01-control"):
        Dataset(tmp_path).cards("web", "en")


def test_card_in_the_file_of_another_language(tmp_path):
    write_cards(tmp_path, "zh", card_fields("control", language="en"))
    with pytest.raises(DatasetError, match="notes-01-control: language 'en' in the zh file"):
        Dataset(tmp_path).cards("web", "zh")


def test_a_file_without_cards(tmp_path):
    write_cards(tmp_path, "en")
    with pytest.raises(DatasetError, match="no cards for web/en"):
        Dataset(tmp_path).cards("web", "en")


def test_an_invalid_card_is_a_card_error(tmp_path):
    write_cards(tmp_path, "en", {**card_fields("control"), "type": "juggle"})
    with pytest.raises(CardError):
        Dataset(tmp_path).cards("web", "en")


def test_missing_file_error_names_the_file_and_the_environment_variable(tmp_path):
    dataset = Dataset(tmp_path)
    with pytest.raises(DatasetError) as error:
        dataset.cards("web", "en")
    assert str(tmp_path / "tasks/web/en.jsonl") in str(error.value) and "$" + DATA_ENV in str(error.value)
    with pytest.raises(DatasetError, match=r"\$DUPLEXCUA_DATA"):
        dataset.item_params("web")


@pytest.mark.parametrize("method, relative", [
    ("item_params", "tasks/web/scoring/items.json"),
    ("pause_steps", "tasks/web/scoring/pause_steps.json"),
    ("effect_field_tiers", "tasks/web/scoring/effect_field_tiers.json"),
    ("violation_params", "tasks/web/scoring/violation_params.json"),
    ("clip_alignment", "manifests/web/clip_alignment.json"),
    ("seed_facts", "env/web/seed_facts.json"),
    ("ui", "env/web/ui.json"),
])
def test_each_table_is_read_from_its_file(tmp_path, method, relative):
    path = tmp_path / relative
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"marker": method}))
    dataset = Dataset(tmp_path)
    assert getattr(dataset, method)("web") == {"marker": method}
    assert dataset.json(relative) == {"marker": method}


def test_json_files_are_parsed_once_per_instance(tmp_path):
    path = tmp_path / "env/web/ui.json"
    path.parent.mkdir(parents=True)
    path.write_text('{"dismiss_labels": ["Close"]}')
    dataset = Dataset(tmp_path)
    first = dataset.ui("web")
    path.write_text('{"dismiss_labels": ["Cancel"]}')
    assert dataset.ui("web") is first
    assert Dataset(tmp_path).ui("web") == {"dismiss_labels": ["Cancel"]}


def test_duplicate_keys_in_a_json_file_are_rejected(tmp_path):
    path = tmp_path / "tasks/web/scoring/items.json"
    path.parent.mkdir(parents=True)
    path.write_text('{"notes-01-A-append": {"cue": "a"}, "notes-01-A-append": {"cue": "b"}}')
    with pytest.raises(DatasetError, match="duplicate key"):
        Dataset(tmp_path).item_params("web")
