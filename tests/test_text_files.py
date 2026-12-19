"""Line endings and encodings: every text file Diya writes is UTF-8, the profile is LF-only,
and everything that reads them uses the same rules (no platform-default codec, no CRLF drift)."""
import dataclasses
import pathlib
import shutil
import subprocess

import pytest

import diya
import diya_config
from dreaming import Dreamer
from fakes import FakeClient, text_reply
from diya_db import Store

ROOT = pathlib.Path(__file__).resolve().parent.parent
BINARY_EXT = {".pdf", ".png", ".jpg", ".jpeg", ".ico", ".woff", ".woff2", ".zip"}
CRLF_OK_EXT = {".bat", ".cmd"}  # Windows batch files genuinely need CRLF (see .gitattributes)
UTF8_BOM = b"\xef\xbb\xbf"
THIRD_PARTY = ("harness/",)  # another project's code, kept byte for byte as received (its MIT licence is in the folder): Diya's rules about its own files do not apply to it


@pytest.fixture
def config(tmp_path):
    return dataclasses.replace(
        diya_config.load_config(),
        db_path=str(tmp_path / "t.db"),
        profile_path=str(tmp_path / "profile.txt"),
        dream_state_path=str(tmp_path / "state.json"),
        dream_pending_path=str(tmp_path / "pending.jsonl"),
        notes_dir=str(tmp_path / "notes"),
    )


def agent_for(config):
    return diya.Agent(config, client=FakeClient())


# --- the old profile file is read as UTF-8, whatever the line endings ---------------------------
# (It is read once, when the agent first needs it, to import its lines as accepted facts: see
# tests/test_switch.py. These pin that the reading itself did not regress.)

def test_a_non_ascii_profile_is_read_as_utf8_not_the_platform_codec(config):
    pathlib.Path(config.profile_path).write_bytes("- Loves café and naïve art\n".encode("utf-8"))
    system = agent_for(config).with_profile([])[0]["content"]
    assert "café" in system and "naïve" in system  # cp1252 would give 'cafÃ©'


def test_crlf_and_mixed_profiles_read_identically_to_lf(config):
    body = {b"- a\n- b\n": None, b"- a\r\n- b\r\n": None, b"- a\r\n- b\n": None}
    seen = set()
    for raw in body:
        pathlib.Path(config.profile_path).write_bytes(raw)
        seen.add(agent_for(config).with_profile([])[0]["content"])
    assert seen == {"What you know about the user so far:\n- a\n- b"}  # no stray \r in any case


def test_a_stray_invalid_byte_does_not_take_chat_down(config):
    pathlib.Path(config.profile_path).write_bytes(b"- fine fact\n- bad \xff byte\n")
    system = agent_for(config).with_profile([])[0]["content"]
    assert "fine fact" in system


def test_notes_are_read_as_utf8(config):
    notes = pathlib.Path(config.notes_dir)
    notes.mkdir()
    (notes / "dentist.txt").write_bytes("Dentist appointment at the café on Tuesday.".encode("utf-8"))
    assert agent_for(config).search_notes("dentist") == "Dentist appointment at the café on Tuesday."


# --- Dreaming writes UTF-8 and LF only -------------------------------------------------------------

def test_a_non_ascii_fact_survives_dreaming_review_and_the_agent(config):
    """The original mismatch (Dreaming wrote UTF-8, the agent read cp1252), end to end through the whole
    path a fact takes now: staged by Dreaming, ingested, accepted, told to the model."""
    from diya_memory import Memory, ingest_queue

    store = Store(config.db_path)
    store.add_message(store.create_thread(), "user", "My cat is called Zoë")
    Dreamer(config, client=FakeClient([text_reply("- cat is called Zoë")])).dream_cycle()
    queue = pathlib.Path(config.dream_pending_path).read_bytes()
    assert "Zoë".encode("utf-8") in queue and b"\r" not in queue  # UTF-8, and no CR anywhere
    memory = Memory(store)
    ingest_queue(memory, config)
    memory.decide(1, "accept", "cli")
    assert "- cat is called Zoë" in agent_for(config).with_profile([])[0]["content"]


def test_the_checkpoint_file_is_lf_only_ascii_json(config):
    Dreamer(config, client=FakeClient()).save_last_dreamed_id(7)
    assert pathlib.Path(config.dream_state_path).read_bytes() == b'{"last_message_id": 7}'


# --- the repository itself: .gitattributes pins LF, and the files honour it ---------------------------

def _git(*args):
    if shutil.which("git") is None:
        pytest.skip("git not available")
    result = subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True)
    if result.returncode != 0:
        pytest.skip("not a git checkout")
    return result.stdout


def test_gitattributes_pins_lf_and_leaves_binaries_alone():
    text = (ROOT / ".gitattributes").read_text(encoding="utf-8")
    assert "* text=auto eol=lf" in text
    for path, expected in (("diya.py", {"eol": "lf", "text": "auto"}), ("archive/dossier/Truffle_Research_Dossier.pdf", {"text": "unset"})):
        attrs = {}
        for line in _git("check-attr", "eol", "text", "--", path).splitlines():
            _, name, value = line.split(": ")
            attrs[name] = value
        assert {k: attrs[k] for k in expected} == expected, path


def test_every_tracked_text_file_is_utf8_without_a_bom_and_has_no_cr():
    problems = []
    for name in _git("ls-files").splitlines():
        path = ROOT / name
        ext = path.suffix.lower()
        if name.startswith(THIRD_PARTY) or ext in BINARY_EXT or not path.is_file():
            continue
        raw = path.read_bytes()
        if raw.startswith(UTF8_BOM):
            problems.append(f"{name}: has a UTF-8 BOM")
        if b"\r" in raw and ext not in CRLF_OK_EXT:
            problems.append(f"{name}: contains CR (CRLF or lone CR) -- line endings are LF only")
        try:
            raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            problems.append(f"{name}: not valid UTF-8 ({exc})")
    assert not problems, "\n".join(problems)


# --- nothing invisible in the source ----------------------------------------------------------------

# Characters that are invisible, or that change how text is displayed: zero-width and bidirectional
# marks, overrides and isolates (Cf), line and paragraph separators, private-use and surrogate code
# points, and control characters other than tab and line ends. In source or docs they hide things from
# a reviewer -- a bidirectional override can make code read differently from how it runs. A test that
# needs one of them writes it as an escape sequence, which is visible in the file.
INVISIBLE_CATEGORIES = {"Cf", "Zl", "Zp", "Co", "Cs"}
SCANNED_EXT = {".py", ".js", ".jsx", ".mjs", ".json", ".md", ".yml", ".yaml", ".toml", ".css", ".txt", ".html", ".ini", ".cfg"}


def find_invisible(text):
    """(line number, code point) for every invisible or display-altering character in `text`."""
    import unicodedata

    found = []
    for number, line in enumerate(text.split("\n"), 1):
        for char in line:
            category = unicodedata.category(char)
            if category in INVISIBLE_CATEGORIES or (category == "Cc" and char not in "\t\r"):
                found.append((number, f"U+{ord(char):04X}"))
    return found


def test_the_invisible_character_finder_finds_what_it_should_and_nothing_else():
    hidden = [chr(0x202E), chr(0x2066), chr(0x200B), chr(0x200D), chr(0xFEFF), chr(0x2028), chr(0xE000), chr(27), chr(0)]
    for char in hidden:
        assert find_invisible(f"a{char}b") == [(1, f"U+{ord(char):04X}")], hex(ord(char))
    assert find_invisible("line one\nline " + chr(0x202E) + "two") == [(2, "U+202E")]  # the line is reported
    ordinary = "caf\u00e9 \u5c71\u7530 \U0001F468 tabs\tand\r\nlines, quotes \u201c\u201d, a dash \u2014, nbsp\u00a0"
    assert find_invisible(ordinary) == []


def test_no_tracked_source_or_doc_contains_an_invisible_or_display_altering_character():
    problems = []
    for name in _git("ls-files").splitlines():
        path = ROOT / name
        if name.startswith(THIRD_PARTY) or path.suffix.lower() not in SCANNED_EXT or not path.is_file() or "node_modules" in path.parts:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue  # test_every_tracked_text_file_is_utf8... reports that
        for number, code_point in find_invisible(text):
            problems.append(f"{name}:{number}: {code_point}")
    assert not problems, "invisible characters (write them as escapes):\n" + "\n".join(problems)
