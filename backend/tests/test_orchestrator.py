"""Phase 2 unit tests for ATLAS Orchestrator QA Supervisor & Tiered Publish Gate."""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

# Ensure backend/ is importable
BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from services import orchestrator


class DummyWS:
    def __init__(self) -> None:
        self.events: list[dict] = []

    async def broadcast(self, data: dict) -> None:
        self.events.append(data)


def _sample_output(**overrides) -> dict:
    base = {
        "channel": "mic-respawn",
        "workflow_stage": "render_ready",
        "title": "Foltyn GTA 6 Clip 06",
        "artifact_paths": [r"C:\Content\channels\mic-respawn\out\clip_06.mp4"],
        "preview_url": "",
        "video_reviewer_verdict": "PASS",
        "campaign_budget_verified": True,
        "copyright_status": "clean",
        "risk_flags": [],
        "recommended_action": "auto_schedule",
        "proposed_publish_at_ist": "2026-12-08 19:00 IST / 22:30 JST",
        "summary": "Clean funded clip, >=1% debate hook, pinned opinion comment ready.",
    }
    base.update(overrides)
    return base


class OrchestratorPhase2Tests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self._db_path = Path(self._tmpdir.name) / "test_jobs.db"
        orchestrator.set_db_path(self._db_path)
        orchestrator.set_qa_supervisor(None)  # use default Phase 2 QA supervisor
        orchestrator.init_db()
        self.ws = DummyWS()
        orchestrator.attach_ws(self.ws)

    async def asyncTearDown(self) -> None:
        await orchestrator.shutdown()
        orchestrator.set_db_path(None)
        self._tmpdir.cleanup()

    async def _drain_watchers(self) -> None:
        for _ in range(10):
            tasks = list(orchestrator._watchers.values())
            if not tasks:
                break
            await asyncio.gather(*tasks, return_exceptions=True)

    async def test_failed_reviewer_triggers_auto_revision_via_send_message(self) -> None:
        """(a) Failed reviewer triggers t3_bridge.send_message revision and increments revision_count."""
        fail_out = _sample_output(
            channel="twist-mechanics",
            video_reviewer_verdict="FAIL",
            recommended_action="revise",
            summary="Pauses 9.2% exceed 6% density cap.",
        )
        pass_out = _sample_output(
            channel="twist-mechanics",
            video_reviewer_verdict="PASS",
            recommended_action="escalate_to_sujay",
            summary="Fixed pauses to 4.1%; 5-stage reviewer PASS.",
        )

        mock_start = AsyncMock(return_value={
            "thread_id": "thread-tm-1",
            "link": "https://app.t3.codes/threads/tm-1",
            "status": "completed",
            "exit_code": 0,
            "output": fail_out,
            "reply": "Render v1 ready.",
            "stderr": "",
        })
        mock_send = AsyncMock(return_value={
            "thread_id": "thread-tm-1",
            "status": "completed",
            "exit_code": 0,
            "output": pass_out,
            "reply": "Render v2 fixed.",
            "stderr": "",
        })
        mock_llm = AsyncMock(side_effect=[
            {"text": json.dumps({"verdict": "REVISE", "needs_sujay_review": False, "notes": "Pauses too high", "revision_instructions": "Re-run make_voice.py --max-pause 0.08."})},
            {"text": json.dumps({"verdict": "PASS", "needs_sujay_review": True, "notes": "Density rules met; show final Short to Sujay before publish.", "revision_instructions": ""})},
        ])

        with patch.object(orchestrator.t3_bridge, "start_thread", mock_start), \
             patch.object(orchestrator.t3_bridge, "send_message", mock_send), \
             patch("services.llm.complete", mock_llm):
            job = await orchestrator.dispatch_job(
                project="content",
                workflow="twist-mechanics",
                message="Produce today's Twist Mechanics Short",
            )
            await self._drain_watchers()

        final = orchestrator.get_job(job["id"])
        assert final is not None
        self.assertEqual(mock_send.await_count, 1)
        self.assertIn("make_voice.py --max-pause 0.08", mock_send.await_args.kwargs["message"])
        self.assertEqual(final["revision_count"], 1)
        # Twist Mechanics always stops at awaiting_sujay after PASS
        self.assertEqual(final["state"], orchestrator.STATE_AWAITING_SUJAY)
        self.assertTrue(any(e["event"] == "approval_needed" for e in self.ws.events))

    async def test_max_revisions_escalates_to_awaiting_sujay(self) -> None:
        """(b) revision_count == 3 escalates to awaiting_sujay without sending a 4th revision."""
        fail_out = _sample_output(
            channel="mic-respawn",
            video_reviewer_verdict="FAIL",
            recommended_action="revise",
            summary="Captions still clipped.",
        )

        mock_start = AsyncMock(return_value={
            "thread_id": "thread-mr-max",
            "link": "https://app.t3.codes/threads/mr-max",
            "status": "completed",
            "exit_code": 0,
            "output": fail_out,
            "reply": "v1 failed",
            "stderr": "",
        })
        mock_send = AsyncMock(return_value={
            "thread_id": "thread-mr-max",
            "status": "completed",
            "exit_code": 0,
            "output": fail_out,
            "reply": "still failed",
            "stderr": "",
        })
        mock_llm = AsyncMock(return_value={
            "text": json.dumps({
                "verdict": "REVISE",
                "notes": "Captions clipped",
                "revision_instructions": "Lift captions 120px above bottom safe zone.",
            })
        })

        with patch.object(orchestrator.t3_bridge, "start_thread", mock_start), \
             patch.object(orchestrator.t3_bridge, "send_message", mock_send), \
             patch("services.llm.complete", mock_llm):
            job = await orchestrator.dispatch_job(
                project="content",
                workflow="mic-respawn",
                message="Produce funded clip",
                max_revisions=3,
            )
            await self._drain_watchers()

        final = orchestrator.get_job(job["id"])
        assert final is not None
        self.assertEqual(final["revision_count"], 3)
        self.assertEqual(mock_send.await_count, 3)
        self.assertEqual(final["state"], orchestrator.STATE_AWAITING_SUJAY)
        self.assertEqual(final["qa_verdict"], "MAX_REVISIONS")
        self.assertTrue(any(e["event"] == "approval_needed" for e in self.ws.events))

    async def test_mic_respawn_clean_funded_clip_auto_schedules(self) -> None:
        """(c) Clean funded Mic Respawn clip routes to auto_schedule and completes as scheduled_or_published."""
        clean_out = _sample_output(channel="mic-respawn")
        published_out = _sample_output(
            channel="mic-respawn",
            workflow_stage="scheduled",
            preview_url="https://youtube.com/shorts/TEST123",
        )

        mock_start = AsyncMock(return_value={
            "thread_id": "thread-mr-auto",
            "link": "https://app.t3.codes/threads/mr-auto",
            "status": "completed",
            "exit_code": 0,
            "output": clean_out,
            "reply": "Ready to schedule.",
            "stderr": "",
        })
        mock_send = AsyncMock(return_value={
            "thread_id": "thread-mr-auto",
            "status": "completed",
            "exit_code": 0,
            "output": published_out,
            "reply": "Scheduled for 19:00 IST / 22:30 JST.",
            "stderr": "",
        })
        mock_llm = AsyncMock(return_value={
            "text": json.dumps({
                "verdict": "PASS",
                "notes": "All Mic Respawn checks passed.",
                "revision_instructions": "",
            })
        })

        with patch.object(orchestrator.t3_bridge, "start_thread", mock_start), \
             patch.object(orchestrator.t3_bridge, "send_message", mock_send), \
             patch("services.llm.complete", mock_llm):
            job = await orchestrator.dispatch_job(
                project="content",
                workflow="mic-respawn",
                message="Produce MCOC funded clip",
            )
            await self._drain_watchers()

        final = orchestrator.get_job(job["id"])
        assert final is not None
        self.assertEqual(mock_send.await_count, 1)
        self.assertIn("ATLAS Opus 5.5 Gate: APPROVED", mock_send.await_args.kwargs["message"])
        self.assertEqual(final["state"], orchestrator.STATE_SCHEDULED_OR_PUBLISHED)
        self.assertEqual(final["qa_verdict"], "AUTO_SCHEDULE")
        self.assertTrue(any(e["event"] == "job_completed" for e in self.ws.events))

    async def test_grain_and_copyright_flags_always_escalate(self) -> None:
        """(d) Intermediate storyboard auto-advances on Opus PASS; needs_sujay_review and copyright flags escalate."""
        # 1. GRAIN storyboard PASS + Opus approves -> auto_advance
        grain_sb = _sample_output(
            channel="grain",
            workflow_stage="storyboard",
            copyright_status="not_applicable",
        )
        decision, _ = orchestrator.evaluate_publish_gate({"workflow": "grain"}, grain_sb, qa_needs_sujay=False)
        self.assertEqual(decision, "auto_advance")

        # 2. Twist Mechanics final render where Opus requests Sujay review -> escalate_to_sujay
        tm_out = _sample_output(
            channel="twist-mechanics",
            workflow_stage="render_ready",
            copyright_status="clean",
        )
        decision, _ = orchestrator.evaluate_publish_gate({"workflow": "twist-mechanics"}, tm_out, qa_needs_sujay=True)
        self.assertEqual(decision, "escalate_to_sujay")

        # 3. Mic Respawn copyright flagged -> escalates immediately without calling send_message
        flagged_out = _sample_output(
            channel="mic-respawn",
            copyright_status="flagged",
            risk_flags=["@MrBeastGaming Content ID claim"],
        )
        mock_start = AsyncMock(return_value={
            "thread_id": "thread-mr-flag",
            "link": "https://app.t3.codes/threads/mr-flag",
            "status": "completed",
            "exit_code": 0,
            "output": flagged_out,
            "reply": "Copyright flagged.",
            "stderr": "",
        })
        mock_send = AsyncMock()
        with patch.object(orchestrator.t3_bridge, "start_thread", mock_start), \
             patch.object(orchestrator.t3_bridge, "send_message", mock_send):
            job = await orchestrator.dispatch_job(
                project="content",
                workflow="mic-respawn",
                message="Produce MrBeast clip",
            )
            await self._drain_watchers()

        final = orchestrator.get_job(job["id"])
        assert final is not None
        self.assertEqual(final["state"], orchestrator.STATE_AWAITING_SUJAY)
        self.assertEqual(mock_send.await_count, 0)

    async def test_exit_code_2_escalates_for_human_input(self) -> None:
        """(e) Worker returning exit code 2 (waiting_for_answer) transitions to awaiting_sujay."""
        mock_start = AsyncMock(return_value={
            "thread_id": "thread-wait-2",
            "link": "https://app.t3.codes/threads/wait-2",
            "status": "waiting_for_answer",
            "exit_code": 2,
            "output": None,
            "reply": "Which hook variant do you prefer?",
            "stderr": "",
        })
        with patch.object(orchestrator.t3_bridge, "start_thread", mock_start):
            job = await orchestrator.dispatch_job(
                project="content",
                workflow="grain",
                message="Draft GRAIN flagship reel",
            )
            await self._drain_watchers()

        final = orchestrator.get_job(job["id"])
        assert final is not None
        self.assertEqual(final["state"], orchestrator.STATE_AWAITING_SUJAY)
        self.assertEqual(final["qa_verdict"], "NEEDS_INPUT")

    async def test_morning_dispatch_reads_briefs_and_locks_once_per_day(self) -> None:
        """(f) Morning dispatch spawns non-skipped briefs once per IST date and respects SQLite lock."""
        briefs_file = Path(self._tmpdir.name) / "latest-briefs.json"
        briefs_file.write_text(
            json.dumps({
                "twist_mechanics": {"title": "Daily TM Short", "prompt": "Produce Twist Mechanics Short"},
                "mic_respawn": [{"title": "MCOC Slot 1", "prompt": "Produce MCOC funded clip"}],
                "grain": {"skip": True, "reason": "Off-day"},
            }),
            encoding="utf-8",
        )
        mock_start = AsyncMock(return_value={
            "thread_id": "thread-morning-1",
            "link": "",
            "status": "completed",
            "exit_code": 0,
            "output": _sample_output(channel="twist-mechanics"),
            "reply": "Done",
            "stderr": "",
        })
        mock_llm = AsyncMock(return_value={
            "text": json.dumps({"verdict": "PASS", "notes": "OK", "revision_instructions": ""})
        })
        with patch.object(orchestrator.t3_bridge, "start_thread", mock_start), \
             patch.object(orchestrator.t3_bridge, "send_message", AsyncMock(return_value={"status": "completed", "exit_code": 0, "reply": "Scheduled", "output": _sample_output(channel="twist-mechanics", workflow_stage="scheduled")})), \
             patch("services.llm.complete", mock_llm):
            first = await orchestrator.run_morning_dispatch(briefs_path=briefs_file, force=False)
            second = await orchestrator.run_morning_dispatch(briefs_path=briefs_file, force=False)
            await self._drain_watchers()

        self.assertTrue(first["ok"])
        self.assertFalse(first["skipped"])
        self.assertEqual(first["dispatched_count"], 2)  # twist_mechanics + mic_respawn; grain skipped
        self.assertTrue(second["ok"])
        self.assertTrue(second["skipped"])
        self.assertEqual(second["reason"], "already_dispatched_today")

    async def test_morning_dispatch_nested_channels_format(self) -> None:
        """(g) Morning dispatch parses nested channels.* format with dispatch: true/false."""
        briefs_file = Path(self._tmpdir.name) / "nested-briefs.json"
        briefs_file.write_text(
            json.dumps({
                "target_date": "2026-12-08",
                "channels": {
                    "twist_mechanics": {
                        "dispatch": True,
                        "title": "The Horse That Could Do Math",
                        "hook_and_density_brief": "Open with Berlin horse tapping 12+9.",
                    },
                    "mic_respawn": {
                        "dispatch": True,
                        "active_funded_priority_campaigns": [{"name": "MCOC", "rate": "$2/1K"}],
                    },
                    "grain": {"dispatch": False, "reason": "Off-day"},
                },
            }),
            encoding="utf-8",
        )
        mock_start = AsyncMock(return_value={
            "thread_id": "thread-nested-1",
            "link": "",
            "status": "completed",
            "exit_code": 0,
            "output": _sample_output(channel="twist-mechanics"),
            "reply": "Done",
            "stderr": "",
        })
        mock_llm = AsyncMock(return_value={
            "text": json.dumps({"verdict": "PASS", "notes": "OK", "revision_instructions": ""})
        })
        with patch.object(orchestrator.t3_bridge, "start_thread", mock_start), \
             patch.object(orchestrator.t3_bridge, "send_message", AsyncMock(return_value={"status": "completed", "exit_code": 0, "reply": "Scheduled", "output": _sample_output(channel="twist-mechanics", workflow_stage="scheduled")})), \
             patch("services.llm.complete", mock_llm):
            res = await orchestrator.run_morning_dispatch(briefs_path=briefs_file, force=True)
            await self._drain_watchers()

        self.assertTrue(res["ok"])
        self.assertEqual(res["dispatched_count"], 2)

    async def test_dismiss_job_hides_from_list_and_nonblocking_start_polls(self) -> None:
        """(h) Dismissed jobs stay hidden from list_jobs; wait=False saves thread_id immediately and polls show_thread."""
        mock_start = AsyncMock(return_value={
            "thread_id": "thread-poll-1",
            "link": "https://app.t3.codes/threads/poll-1",
            "status": "started",
            "exit_code": 0,
            "output": None,
            "reply": "",
            "stderr": "",
        })
        mock_show = AsyncMock(return_value={
            "thread_id": "thread-poll-1",
            "link": "https://app.t3.codes/threads/poll-1",
            "status": "completed",
            "pending_request_count": 0,
            "latest_run_id": "run-1",
            "messages": [{"role": "assistant", "text": json.dumps(_sample_output(channel="mic-respawn"))}],
            "error": None,
        })
        mock_send = AsyncMock(return_value={
            "thread_id": "thread-poll-1",
            "status": "completed",
            "exit_code": 0,
            "output": _sample_output(channel="mic-respawn", workflow_stage="scheduled"),
            "reply": "Scheduled",
            "stderr": "",
        })
        mock_llm = AsyncMock(return_value={
            "text": json.dumps({"verdict": "PASS", "needs_sujay_review": False, "notes": "Clean", "revision_instructions": ""})
        })
        with patch.object(orchestrator.t3_bridge, "start_thread", mock_start), \
             patch.object(orchestrator.t3_bridge, "show_thread", mock_show), \
             patch.object(orchestrator.t3_bridge, "send_message", mock_send), \
             patch.object(orchestrator, "POLL_WATCH_INTERVAL_SECONDS", 0.01), \
             patch("services.orchestrator.asyncio.sleep", AsyncMock()), \
             patch("services.llm.complete", mock_llm):
            job = await orchestrator.dispatch_job(
                project="content",
                workflow="mic-respawn",
                message="Produce MCOC clip",
            )
            await self._drain_watchers()

        final = orchestrator.get_job(job["id"])
        assert final is not None
        self.assertEqual(final["thread_id"], "thread-poll-1")
        self.assertEqual(final["state"], orchestrator.STATE_SCHEDULED_OR_PUBLISHED)

        # Dismiss hides it from default list_jobs()
        await orchestrator.dismiss_job(job["id"])
        visible_ids = [j["id"] for j in orchestrator.list_jobs()]
        self.assertNotIn(job["id"], visible_ids)

    async def test_adopt_thread_and_multimodal_qa_content(self) -> None:
        """(i) Opt-in adopt_thread tracks external thread & multimodal QA attaches script + image blocks."""
        # Create sample script + tiny PNG artifact on disk
        script_p = Path(self._tmpdir.name) / "BEAT_SHEET.md"
        script_p.write_text("# Hook\n0.0s: Why spies mailed Monopoly games.", encoding="utf-8")
        img_p = Path(self._tmpdir.name) / "STORYBOARD_v1.png"
        img_p.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)

        out = _sample_output(
            channel="grain",
            workflow_stage="storyboard",
            artifact_paths=[str(script_p), str(img_p)],
        )
        blocks = await orchestrator._build_multimodal_qa_content(
            {"id": "job_mm", "workflow": "grain", "title": "Test", "revision_count": 0, "max_revisions": 3},
            out,
            "Completed storyboard.",
        )
        self.assertTrue(any(b.get("type") == "image" for b in blocks))
        self.assertTrue(any("Why spies mailed Monopoly games" in b.get("text", "") for b in blocks))

        # Test adopt_thread idempotency + monitoring
        mock_show = AsyncMock(return_value={
            "thread_id": "mcp:ext-123",
            "title": "External Manual Reel",
            "link": "https://app.t3.codes/threads/ext-123",
            "status": "completed",
            "pending_request_count": 0,
            "latest_run_id": "run-ext-1",
            "messages": [{"role": "assistant", "text": json.dumps(out)}],
            "error": None,
        })
        mock_send = AsyncMock(return_value={
            "thread_id": "mcp:ext-123",
            "status": "completed",
            "exit_code": 0,
            "output": _sample_output(channel="grain", workflow_stage="render_ready"),
            "reply": "Done",
            "stderr": "",
        })
        mock_llm = AsyncMock(return_value={
            "text": json.dumps({"verdict": "PASS", "needs_sujay_review": True, "notes": "Looks sharp.", "revision_instructions": ""})
        })
        with patch.object(orchestrator.t3_bridge, "show_thread", mock_show), \
             patch.object(orchestrator.t3_bridge, "send_message", mock_send), \
             patch.object(orchestrator, "POLL_WATCH_INTERVAL_SECONDS", 0.01), \
             patch("services.orchestrator.asyncio.sleep", AsyncMock()), \
             patch("services.llm.complete", mock_llm):
            adopted = await orchestrator.adopt_thread(
                thread_id="mcp:ext-123",
                workflow="grain",
                project="content",
            )
            adopted_again = await orchestrator.adopt_thread(thread_id="mcp:ext-123", workflow="grain")
            await self._drain_watchers()

        self.assertEqual(adopted["id"], adopted_again["id"])
        final = orchestrator.get_job(adopted["id"])
        assert final is not None
        self.assertEqual(final["thread_id"], "mcp:ext-123")
        self.assertEqual(final["state"], orchestrator.STATE_AWAITING_SUJAY)


if __name__ == "__main__":
    unittest.main()
