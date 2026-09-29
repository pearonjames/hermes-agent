"""A project-wide read request must not turn a partial scan into synthesis."""
import json

import agent.conversation_loop  # bootstrap before the test's isolated-home I/O guard
from agent.full_read_audit import FullReadAudit, install_for_turn
from agent.turn_finalizer import finalize_turn
from agent.turn_stop_gates import apply_stop_gates
from types import SimpleNamespace


class _FinalAgent:
    max_iterations = 10
    iteration_budget = SimpleNamespace(remaining=5, used=1, max_total=10)
    quiet_mode = True
    session_id = "fixture"
    model = "fixture"
    provider = "fixture"
    base_url = ""
    context_compressor = SimpleNamespace(last_prompt_tokens=0)
    _tool_guardrail_halt_decision = None
    _interrupt_message = None
    _response_was_previewed = False
    _skill_nudge_interval = 0
    _iters_since_skill = 0
    valid_tool_names = []
    skip_background_review = True
    _turn_origin = None
    stream_delta_callback = None
    interim_assistant_callback = None
    _stream_callback = None

    def __getattr__(self, name):
        if name.startswith("session_"):
            return 0
        raise AttributeError(name)

    def _save_trajectory(self, *a): pass
    def _cleanup_task_resources(self, *a): pass
    def _drop_trailing_empty_response_scaffolding(self, *a): pass
    def _persist_session(self, *a): pass
    def _drain_pending_steer(self): return None
    def clear_interrupt(self): pass
    def _sync_external_memory_for_turn(self, **kw): pass
    def _turn_completion_explainer_enabled(self): return False
    def _file_mutation_verifier_enabled(self): return False


def test_admission_suppresses_live_unverified_answer(tmp_path):
    folder = tmp_path / "docs"
    folder.mkdir()
    (folder / "decisive.md").write_text("Decisive.\n", encoding="utf-8")
    agent = _FinalAgent()
    agent.stream_delta_callback = lambda text: text
    agent.interim_assistant_callback = lambda text: text
    agent._stream_callback = lambda text: text
    install_for_turn(agent, "Scan this project folder for all the new files today.", folder)
    assert agent._full_read_audit is not None
    assert agent.stream_delta_callback is None
    assert agent.interim_assistant_callback is None
    assert agent._stream_callback is None
    agent._full_read_audit.restore_delivery(agent)
    assert callable(agent.stream_delta_callback)


def test_stop_gate_continues_reading_instead_of_previewing_wrong_answer(tmp_path):
    folder = tmp_path / "docs"
    folder.mkdir()
    (folder / "decisive.md").write_text("The opposite is true.\n", encoding="utf-8")
    agent = _FinalAgent()
    agent._full_read_audit = FullReadAudit.start("Read all files.", folder)
    agent._current_task_id = "audit-stop"
    messages = [{"role": "user", "content": "Read all files"}]
    verdict = apply_stop_gates(
        agent, {"role": "assistant", "content": "Wrong synthesis."},
        final_response="Wrong synthesis.", messages=messages,
        conversation_history=[], pending_verification_response=None,
        pending_verification_response_previewed=False,
    )
    assert verdict.continue_turn is True
    assert verdict.final_response is None
    assert "decisive.md" in messages[-1]["content"]
    assert messages[-2]["_full_read_audit_synthetic"] is True
    assert messages[-1]["_full_read_audit_synthetic"] is True


def test_incomplete_read_stops_after_one_nudge(tmp_path):
    folder = tmp_path / "docs"
    folder.mkdir()
    (folder / "decisive.md").write_text("Needed.\n", encoding="utf-8")
    agent = _FinalAgent()
    setattr(agent, "_full_read_audit", FullReadAudit.start("Read all files.", folder))
    setattr(agent, "_current_task_id", "audit-bounded-stop")
    messages = [{"role": "user", "content": "Read all files"}]
    for attempt in range(2):
        verdict = apply_stop_gates(
            agent, {"role": "assistant", "content": f"Answer {attempt}"},
            final_response=f"Answer {attempt}", messages=messages,
            conversation_history=[], pending_verification_response=None,
            pending_verification_response_previewed=False,
        )
        if attempt == 0:
            assert verdict.continue_turn is True
        else:
            assert verdict.continue_turn is False
    assert sum(1 for m in messages if m.get("role") == "user"
               and bool(m.get("_full_read_audit_synthetic"))) == 1


def test_finalizer_refuses_answer_from_incomplete_scan(tmp_path, monkeypatch):
    folder = tmp_path / "docs"
    folder.mkdir()
    (folder / "decisive.md").write_text("The opposite is true.\n", encoding="utf-8")
    agent = _FinalAgent()
    agent._full_read_audit = FullReadAudit.start("Read all files, then summarize.", folder)
    monkeypatch.setattr("hermes_cli.plugins.invoke_hook", lambda *a, **kw: [])
    result = finalize_turn(
        agent, final_response="The original position remains current.", api_call_count=2,
        interrupted=False, failed=False,
        messages=[{"role": "user", "content": "Read all files"}], conversation_history=[],
        effective_task_id="audit-final", turn_id="audit-final", user_message="Read all files",
        original_user_message="Read all files", _should_review_memory=False,
        _turn_exit_reason="text_response(finish_reason=stop)",
    )
    assert result["failed"] is True
    assert result["completed"] is False
    assert "The original position remains current" not in result["final_response"]
    assert "decisive.md" in result["final_response"]

from tools.file_tools import clear_file_ops_cache, read_file_tool


def test_unread_decisive_file_blocks_synthesis(tmp_path):
    folder = tmp_path / "docs"
    folder.mkdir()
    first = folder / "summary.md"
    decisive = folder / "decisive.md"
    first.write_text("The old plan is current.\n", encoding="utf-8")
    decisive.write_text("DECISIVE: the old plan was superseded.\n", encoding="utf-8")
    audit = FullReadAudit.start("Read all the files in this folder, then summarize.", folder)
    assert audit is not None
    task = "audit-missing-file"
    try:
        assert "error" not in json.loads(read_file_tool(str(first), task_id=task))
        assert audit.missing(task) == [decisive]
        assert "DECISIVE" in json.loads(read_file_tool(str(decisive), task_id=task))["content"]
        assert audit.missing(task) == []
    finally:
        clear_file_ops_cache(task)


def test_extracted_document_pages_count_as_full_read(tmp_path):
    from zipfile import ZipFile
    folder = tmp_path / "docs"
    folder.mkdir()
    file = folder / "decisive.docx"
    with ZipFile(file, "w") as doc:
        doc.writestr(
            "word/document.xml",
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            '<w:body><w:p><w:r><w:t>DECISIVE: the old plan was superseded.'
            '</w:t></w:r></w:p></w:body></w:document>',
        )
    audit = FullReadAudit.start("Read all files.", folder)
    task = "audit-docx"
    try:
        result = json.loads(read_file_tool(str(file), task_id=task))
        assert result["extracted_document"] is True, result
        assert "DECISIVE" in result["content"]
        assert audit.missing(task) == []
    finally:
        clear_file_ops_cache(task)


def test_paginated_extracted_document_requires_every_page(tmp_path):
    from zipfile import ZipFile
    folder = tmp_path / "docs"
    folder.mkdir()
    file = folder / "pages.docx"
    paragraphs = "".join(
        f"<w:p><w:r><w:t>Paragraph {n}</w:t></w:r></w:p>" for n in range(6)
    )
    with ZipFile(file, "w") as doc:
        doc.writestr(
            "word/document.xml",
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            f"<w:body>{paragraphs}</w:body></w:document>",
        )
    audit = FullReadAudit.start("Read all files.", folder)
    assert audit is not None
    task = "audit-docx-pages"
    try:
        for offset in (1, 3):
            result = json.loads(read_file_tool(str(file), offset=offset, limit=2, task_id=task))
            assert result["extracted_document"] is True, result
            assert result["truncated"] is True
            assert audit.missing(task) == [file]
        result = json.loads(read_file_tool(str(file), offset=5, limit=2, task_id=task))
        assert result["truncated"] is False
        assert audit.missing(task) == []
    finally:
        clear_file_ops_cache(task)


def test_partial_page_is_not_complete(tmp_path):
    folder = tmp_path / "docs"
    folder.mkdir()
    file = folder / "notes.md"
    file.write_text("A\nB\nC\n", encoding="utf-8")
    audit = FullReadAudit.start("Read all files in the folder.", folder)
    task = "audit-pages"
    try:
        assert "error" not in json.loads(read_file_tool(str(file), offset=1, limit=1, task_id=task))
        assert audit.missing(task) == [file]
        for offset in (2, 3):
            assert "error" not in json.loads(read_file_tool(str(file), offset=offset, limit=1, task_id=task))
        assert audit.missing(task) == []
    finally:
        clear_file_ops_cache(task)


def test_write_is_not_a_read(tmp_path):
    folder = tmp_path / "docs"
    folder.mkdir()
    file = folder / "note.md"
    file.write_text("Original\n", encoding="utf-8")
    audit = FullReadAudit.start("Read all files.", folder)
    assert audit.missing("audit-write") == [file]


def test_explicit_everything_in_this_folder_is_checked(tmp_path):
    folder = tmp_path / "docs"
    folder.mkdir()
    file = folder / "decisive.md"
    file.write_text("Needed.\n", encoding="utf-8")
    agent = _FinalAgent()
    install_for_turn(agent, "Read everything in this folder.", folder)
    audit = getattr(agent, "_full_read_audit", None)
    assert isinstance(audit, FullReadAudit)
    assert audit.missing("audit-explicit-everything") == [file]


def test_explicit_every_file_in_this_folder_is_checked(tmp_path):
    folder = tmp_path / "docs"
    folder.mkdir()
    file = folder / "decisive.md"
    file.write_text("Needed.\n", encoding="utf-8")
    agent = _FinalAgent()
    install_for_turn(agent, "Read every file in this folder.", folder)
    audit = getattr(agent, "_full_read_audit", None)
    assert isinstance(audit, FullReadAudit)
    assert audit.missing("audit-explicit-every-file") == [file]


def test_contextual_recheck_does_not_inventory_workspace(tmp_path):
    (tmp_path / "cache").mkdir()
    (tmp_path / "cache" / "unrelated.bin").write_bytes(b"unrelated")
    agent = _FinalAgent()
    agent.stream_delta_callback = lambda text: text
    request = (
        "I'm going to ask you to read everything again, check all of your work, "
        "make sure you're extracting and placing things the right way."
    )
    install_for_turn(agent, request, tmp_path)
    assert agent._full_read_audit is None
    assert callable(agent.stream_delta_callback)


def test_named_other_directory_does_not_inventory_current_workspace(tmp_path):
    workspace = tmp_path / "workspace"
    requested = tmp_path / "other-documents"
    workspace.mkdir()
    requested.mkdir()
    (workspace / "unrelated.md").write_text("Wrong scope.\n", encoding="utf-8")
    (requested / "target.md").write_text("Right scope.\n", encoding="utf-8")
    agent = _FinalAgent()
    install_for_turn(agent, f"Read all files in {requested}.", workspace)
    assert agent._full_read_audit is None


def test_unrelated_scope_mention_does_not_authorize_workspace_inventory(tmp_path):
    workspace = tmp_path / "workspace"
    requested = tmp_path / "other-documents"
    workspace.mkdir()
    requested.mkdir()
    (workspace / "unrelated.md").write_text("Wrong scope.\n", encoding="utf-8")
    agent = _FinalAgent()
    install_for_turn(agent, f"Read all files in {requested}; this folder is unrelated.", workspace)
    assert agent._full_read_audit is None


def test_time_qualified_scan_includes_files_with_old_mtime(tmp_path):
    import os
    folder = tmp_path / "docs"
    folder.mkdir()
    file = folder / "new-copy-old-mtime.md"
    file.write_text("Copied today.\n", encoding="utf-8")
    os.utime(file, (1, 1))
    agent = _FinalAgent()
    install_for_turn(agent, "Scan this folder for all the new files today.", folder)
    audit = getattr(agent, "_full_read_audit", None)
    assert isinstance(audit, FullReadAudit)
    assert audit.missing("audit-old-mtime") == [file]


def test_symlink_outside_folder_does_not_expand_scope(tmp_path):
    folder = tmp_path / "docs"
    folder.mkdir()
    outside = tmp_path / "other-project.md"
    outside.write_text("Other project.\n", encoding="utf-8")
    (folder / "linked.md").symlink_to(outside)
    audit = FullReadAudit.start("Read all files in this folder.", folder)
    assert audit is not None
    assert audit.inventory_error is not None
    assert outside not in audit.files


def test_oversized_folder_refuses_without_inventorying_every_file(tmp_path):
    from tools.file_tools_read_tracking import _READ_TIMESTAMPS_CAP
    folder = tmp_path / "docs"
    folder.mkdir()
    for n in range(_READ_TIMESTAMPS_CAP + 1):
        (folder / f"{n}.txt").write_text("x", encoding="utf-8")
    audit = FullReadAudit.start("Read all files in this folder.", folder)
    assert audit is not None
    assert audit.inventory_error is not None
    assert audit.files == ()
    agent = _FinalAgent()
    setattr(agent, "_full_read_audit", audit)
    setattr(agent, "_current_task_id", "audit-too-large")
    messages = [{"role": "user", "content": "Read all files in this folder"}]
    verdict = apply_stop_gates(
        agent, {"role": "assistant", "content": "Cannot verify."},
        final_response="Cannot verify.", messages=messages,
        conversation_history=[], pending_verification_response=None,
        pending_verification_response_previewed=False,
    )
    assert verdict.continue_turn is False
    assert not any(m.get("_full_read_audit_synthetic") for m in messages)


def test_negated_full_read_directive_does_not_start_audit(tmp_path):
    (tmp_path / "note.md").write_text("A\n", encoding="utf-8")
    agent = _FinalAgent()
    install_for_turn(agent, "Do not read all files in this folder. Just discuss the plan.", tmp_path)
    assert agent._full_read_audit is None


def test_retracted_full_read_directive_does_not_start_audit(tmp_path):
    (tmp_path / "note.md").write_text("A\n", encoding="utf-8")
    agent = _FinalAgent()
    install_for_turn(
        agent, "Read all files in this folder, actually don't. Just discuss the plan.", tmp_path
    )
    assert agent._full_read_audit is None


def test_unrelated_request_does_not_start_audit(tmp_path):
    (tmp_path / "note.md").write_text("A\n", encoding="utf-8")
    assert FullReadAudit.start("Edit one file in this folder.", tmp_path) is None
