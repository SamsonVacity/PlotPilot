import sqlite3
import json

from application.engine.services.autopilot_recovery_policy import AutopilotRecoveryPolicy


class _Db:
    def __init__(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(
            """
            CREATE TABLE novels (
                id TEXT PRIMARY KEY,
                current_stage TEXT DEFAULT 'writing',
                autopilot_status TEXT DEFAULT 'running',
                target_chapters INTEGER DEFAULT 0
            );
            CREATE TABLE chapters (
                id TEXT PRIMARY KEY,
                novel_id TEXT NOT NULL,
                number INTEGER NOT NULL,
                status TEXT DEFAULT 'draft',
                content TEXT DEFAULT '',
                outline TEXT DEFAULT '',
                word_count INTEGER DEFAULT 0,
                updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(novel_id, number)
            );
            CREATE TABLE story_nodes (
                id TEXT PRIMARY KEY,
                novel_id TEXT NOT NULL,
                number INTEGER NOT NULL,
                node_type TEXT NOT NULL,
                outline TEXT DEFAULT '',
                metadata TEXT DEFAULT '{}',
                updated_at TEXT DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE ai_invocation_sessions (
                id TEXT PRIMARY KEY,
                operation TEXT,
                status TEXT,
                context_json TEXT DEFAULT '{}',
                metadata_json TEXT DEFAULT '{}',
                updated_at TEXT DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE ai_adoption_decisions (
                id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL,
                attempt_id TEXT DEFAULT '',
                decision TEXT DEFAULT 'accepted',
                accepted_by TEXT DEFAULT ''
            );
            CREATE TABLE variable_values (
                id TEXT PRIMARY KEY,
                variable_key TEXT NOT NULL,
                scope_level TEXT NOT NULL DEFAULT 'global',
                scope_key TEXT NOT NULL DEFAULT 'global',
                value_json TEXT NOT NULL,
                value_hash TEXT NOT NULL DEFAULT '',
                version_number INTEGER NOT NULL DEFAULT 1,
                is_current INTEGER NOT NULL DEFAULT 1,
                source_session_id TEXT NOT NULL DEFAULT '',
                source_attempt_id TEXT NOT NULL DEFAULT '',
                source_trace_id TEXT NOT NULL DEFAULT '',
                source_node_key TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                metadata_json TEXT NOT NULL DEFAULT '{}'
            );
            """
        )

    def execute(self, sql, params=()):
        return self.conn.execute(sql, params)

    def fetch_one(self, sql, params=()):
        row = self.conn.execute(sql, params).fetchone()
        return dict(row) if row else None

    def fetch_all(self, sql, params=()):
        return [dict(row) for row in self.conn.execute(sql, params).fetchall()]

    def commit(self):
        self.conn.commit()


def test_recovery_policy_retries_writing_and_discards_transient_generation():
    db = _Db()
    db.execute("INSERT INTO novels (id, current_stage) VALUES ('novel-1', 'writing')")
    db.execute("INSERT INTO chapters (id, novel_id, number, status, content) VALUES ('c1', 'novel-1', 1, 'draft', '半章')")

    decision = AutopilotRecoveryPolicy(db).decide_on_start("novel-1")

    assert decision.next_stage == "writing"
    assert decision.chapter_number == 1
    assert decision.discard_transient_generation is True
    assert decision.reason == "retry_writing_step"


def test_recovery_policy_preserves_completed_chapter_for_auditing():
    db = _Db()
    db.execute("INSERT INTO novels (id, current_stage) VALUES ('novel-1', 'auditing')")
    db.execute("INSERT INTO chapters (id, novel_id, number, status, content) VALUES ('c1', 'novel-1', 2, 'completed', '完整正文')")

    decision = AutopilotRecoveryPolicy(db).decide_on_start("novel-1")

    assert decision.next_stage == "auditing"
    assert decision.chapter_number == 2
    assert decision.discard_transient_generation is False
    assert decision.reason == "completed_chapter_reaudit"


def test_recovery_policy_preserves_paused_review_gate():
    db = _Db()
    db.execute("INSERT INTO novels (id, current_stage) VALUES ('novel-1', 'paused_for_review')")

    decision = AutopilotRecoveryPolicy(db).decide_on_start("novel-1")

    assert decision.next_stage == "paused_for_review"
    assert decision.preserve_review_gate is True
    assert decision.clear_pending_invocation is False
    assert decision.discard_transient_invocations is False


def test_recovery_policy_discards_stopped_paused_prose_review_gate():
    db = _Db()
    db.execute(
        "INSERT INTO novels (id, current_stage, autopilot_status) VALUES ('novel-1', 'paused_for_review', 'stopped')"
    )
    db.execute(
        "INSERT INTO chapters (id, novel_id, number, status, content) VALUES ('c1', 'novel-1', 1, 'draft', '')"
    )
    db.execute(
        """
        INSERT INTO ai_invocation_sessions (id, operation, status, context_json, metadata_json)
        VALUES (
          's-prose',
          'autopilot.chapter.prose',
          'completed',
          '{"novel_id":"novel-1","chapter_number":1}',
          '{"stage":"writing","commit_owner":"story_pipeline_save_step"}'
        )
        """
    )
    db.execute(
        """
        INSERT INTO variable_values
          (id, variable_key, scope_level, scope_key, value_json, is_current, source_session_id)
        VALUES
          ('v1', 'chapter.prose.draft', 'novel', 'novel_id:novel-1|chapter_number:1', '"旧正文"', 1, 's-prose')
        """
    )

    policy = AutopilotRecoveryPolicy(db)
    decision = policy.decide_on_start("novel-1")

    assert decision.next_stage == "writing"
    assert decision.preserve_review_gate is False
    assert decision.discard_transient_generation is True
    assert decision.discard_transient_invocations is True
    assert decision.reason == "discard_interrupted_review_gate"

    policy.apply_transient_cleanup(decision)

    assert db.fetch_one("SELECT status FROM ai_invocation_sessions WHERE id = 's-prose'")["status"] == "cancelled"
    assert db.fetch_one("SELECT is_current FROM variable_values WHERE id = 'v1'")["is_current"] == 0


def test_recovery_policy_discards_stopped_paused_macro_review_gate_before_structure_applied():
    db = _Db()
    db.execute(
        "INSERT INTO novels (id, current_stage, autopilot_status) VALUES ('novel-1', 'paused_for_review', 'stopped')"
    )
    db.execute(
        """
        INSERT INTO ai_invocation_sessions (id, operation, status, context_json, metadata_json)
        VALUES (
          's-macro',
          'autopilot.macro.plan',
          'completed',
          '{"novel_id":"novel-1"}',
          '{"stage":"planning"}'
        )
        """
    )
    db.execute(
        """
        INSERT INTO variable_values
          (id, variable_key, scope_level, scope_key, value_json, is_current, source_session_id)
        VALUES
          ('v1', 'novel.planning.macro.parts', 'novel', 'novel_id:novel-1', '[]', 1, 's-macro')
        """
    )

    policy = AutopilotRecoveryPolicy(db)
    decision = policy.decide_on_start("novel-1")

    assert decision.next_stage == "macro_planning"
    assert decision.discard_transient_invocations is True

    policy.apply_transient_cleanup(decision)

    assert db.fetch_one("SELECT status FROM ai_invocation_sessions WHERE id = 's-macro'")["status"] == "cancelled"
    assert db.fetch_one("SELECT is_current FROM variable_values WHERE id = 'v1'")["is_current"] == 0


def test_recovery_policy_preserves_legacy_writing_resume_semantics():
    db = _Db()
    db.execute("INSERT INTO novels (id, current_stage) VALUES ('novel-1', 'writing')")
    db.execute("INSERT INTO chapters (id, novel_id, number, status, content) VALUES ('c1', 'novel-1', 1, 'draft', '半章')")

    decision = AutopilotRecoveryPolicy(db, story_pipeline_writing_enabled=False).decide_on_start("novel-1")

    assert decision.next_stage == "writing"
    assert decision.chapter_number == 1
    assert decision.discard_transient_generation is False
    assert decision.reason == "resume_legacy_writing"


def test_recovery_cleanup_discards_transient_chapter_preplan_for_writing_retry():
    db = _Db()
    preplan_metadata = {
        "act_chapter_plan": {
            "number": 1,
            "title": "第1章",
            "main_event": "轻量主事件",
            "handoff_from_previous": "本幕入口",
            "handoff_to_next": "下一章钩子",
            "required_threads": ["主线"],
        },
        "chapter_preplan": {
            "detail_outline": "一、开篇切入点：临时七段细纲",
            "continuity_context": "坏的连续性上下文",
        },
    }
    db.execute(
        "INSERT INTO novels (id, current_stage, autopilot_status) VALUES ('novel-1', 'writing', 'stopped')"
    )
    db.execute(
        """
        INSERT INTO story_nodes (id, novel_id, number, node_type, outline, metadata)
        VALUES ('sn-1', 'novel-1', 1, 'chapter', '一、开篇切入点：临时七段细纲', ?)
        """,
        (json.dumps(preplan_metadata, ensure_ascii=False),),
    )
    db.execute(
        """
        INSERT INTO chapters (id, novel_id, number, status, content)
        VALUES ('c1', 'novel-1', 1, 'draft', '半章草稿')
        """
    )
    db.execute(
        """
        INSERT INTO variable_values
          (id, variable_key, scope_level, scope_key, value_json, is_current, source_node_key)
        VALUES
          ('v-preplan-outline', 'chapter.outline', 'chapter', 'novel_id:novel-1|chapter_number:1', '"七段细纲"', 1, 'planning-chapter-preplan'),
          ('v-preplan-context', 'chapter.continuity_context', 'chapter', 'novel_id:novel-1|chapter_number:1', '"坏上下文"', 1, 'planning-chapter-preplan'),
          ('v-act-outline', 'chapter.outline', 'chapter', 'novel_id:novel-1|chapter_number:1', '"轻量链条"', 1, 'planning-act')
        """
    )

    policy = AutopilotRecoveryPolicy(db)
    decision = policy.decide_on_start("novel-1")
    assert decision.discard_transient_generation is True

    policy.apply_transient_cleanup(decision)

    story_node = db.fetch_one("SELECT outline, metadata FROM story_nodes WHERE id = 'sn-1'")
    chapter = db.fetch_one("SELECT outline, content, word_count, status FROM chapters WHERE id = 'c1'")
    preplan_flags = {
        row["id"]: row["is_current"]
        for row in db.fetch_all(
            "SELECT id, is_current FROM variable_values WHERE id LIKE 'v-preplan-%'",
            (),
        )
    }
    act_flag = db.fetch_one("SELECT is_current FROM variable_values WHERE id = 'v-act-outline'")["is_current"]

    assert "主事件：轻量主事件" in story_node["outline"]
    assert "chapter_preplan" not in json.loads(story_node["metadata"])
    assert chapter["content"] == ""
    assert chapter["word_count"] == 0
    assert chapter["status"] == "draft"
    assert "主事件：轻量主事件" in chapter["outline"]
    assert preplan_flags == {"v-preplan-outline": 0, "v-preplan-context": 0}
    assert act_flag == 1


def test_recovery_cleanup_cancels_only_retryable_pending_invocations():
    db = _Db()
    db.execute("INSERT INTO novels (id, current_stage) VALUES ('novel-1', 'writing')")
    db.execute(
        """
        INSERT INTO ai_invocation_sessions (id, operation, status, context_json, metadata_json)
        VALUES
          ('s-retry', 'autopilot.chapter.prose', 'generating', '{"novel_id":"novel-1"}', '{"stage":"writing"}'),
          ('s-review', 'autopilot.chapter.review', 'awaiting_acceptance', '{"novel_id":"novel-1"}', '{"stage":"paused_for_review"}'),
          ('s-human', 'autopilot.chapter.prose', 'awaiting_acceptance', '{"novel_id":"novel-1"}', '{"stage":"writing"}')
        """
    )
    db.execute(
        "INSERT INTO ai_adoption_decisions (id, session_id, accepted_by) VALUES ('d1', 's-human', 'user')"
    )

    policy = AutopilotRecoveryPolicy(db)
    decision = policy.decide_on_start("novel-1")
    assert decision.clear_pending_invocation is True

    policy.apply_transient_cleanup(decision)

    statuses = {
        row["id"]: row["status"]
        for row in db.fetch_all("SELECT id, status FROM ai_invocation_sessions", ())
    }
    assert statuses["s-retry"] == "cancelled"
    assert statuses["s-review"] == "awaiting_acceptance"
    assert statuses["s-human"] == "awaiting_acceptance"


# ── completed 不是终态：目标章数上调后必须能自动续写 ──────────────────────────

def _seed_completed_novel(db, *, target_chapters, completed_numbers):
    db.execute(
        "INSERT INTO novels (id, current_stage, autopilot_status, target_chapters) "
        "VALUES ('novel-1', 'completed', 'stopped', ?)",
        (target_chapters,),
    )
    for number in completed_numbers:
        db.execute(
            "INSERT INTO chapters (id, novel_id, number, status) VALUES (?, 'novel-1', ?, 'completed')",
            (f"c{number}", number),
        )


def test_completed_reopens_writing_when_target_chapters_raised():
    """目标从 2 章调到 5 章：completed 必须回到 writing，而不是空转。"""
    db = _Db()
    _seed_completed_novel(db, target_chapters=5, completed_numbers=[1, 2])
    db.execute(
        "INSERT INTO story_nodes (id, novel_id, number, node_type) VALUES ('sn-3', 'novel-1', 3, 'chapter')"
    )

    decision = AutopilotRecoveryPolicy(db, story_pipeline_writing_enabled=True).decide_on_start("novel-1")

    assert decision.next_stage == "writing"
    assert decision.chapter_number == 3
    assert decision.reason == "reopen_completed_below_target"
    assert decision.clear_stop_signal is True
    # 上一次中断留下的半章与章前规划必须丢弃，否则会带着脏草稿续写
    assert decision.discard_transient_generation is True


def test_completed_reopens_act_planning_when_next_chapter_has_no_node():
    """下一章还没规划出章节点：先回幕级规划，不能直接进写作。"""
    db = _Db()
    _seed_completed_novel(db, target_chapters=5, completed_numbers=[1, 2])
    db.execute(
        "INSERT INTO story_nodes (id, novel_id, number, node_type) VALUES ('sn-v1', 'novel-1', 1, 'volume')"
    )

    decision = AutopilotRecoveryPolicy(db, story_pipeline_writing_enabled=True).decide_on_start("novel-1")

    assert decision.next_stage == "act_planning"
    assert decision.reason == "reopen_completed_below_target"


def test_completed_reopens_macro_planning_when_structure_missing():
    db = _Db()
    _seed_completed_novel(db, target_chapters=5, completed_numbers=[])

    decision = AutopilotRecoveryPolicy(db, story_pipeline_writing_enabled=True).decide_on_start("novel-1")

    assert decision.next_stage == "macro_planning"
    assert decision.reason == "reopen_completed_below_target"


def test_completed_reopens_writing_in_legacy_mode_without_chapter_node():
    """旧版写作不依赖 story_nodes：只要还有未完成章节就直接续写。"""
    db = _Db()
    _seed_completed_novel(db, target_chapters=5, completed_numbers=[1, 2])

    decision = AutopilotRecoveryPolicy(db, story_pipeline_writing_enabled=False).decide_on_start("novel-1")

    assert decision.next_stage == "writing"
    assert decision.chapter_number == 3


def test_completed_stays_completed_when_target_reached():
    db = _Db()
    _seed_completed_novel(db, target_chapters=2, completed_numbers=[1, 2])

    decision = AutopilotRecoveryPolicy(db, story_pipeline_writing_enabled=True).decide_on_start("novel-1")

    assert decision.next_stage == "completed"
    assert decision.reason == "completed"
    assert decision.clear_stop_signal is False


def test_completed_stays_completed_when_target_unknown():
    """target_chapters 缺失/为 0 时不做臆测，保持原判定。"""
    db = _Db()
    db.execute(
        "INSERT INTO novels (id, current_stage, autopilot_status, target_chapters) "
        "VALUES ('novel-1', 'completed', 'stopped', 0)"
    )

    decision = AutopilotRecoveryPolicy(db, story_pipeline_writing_enabled=True).decide_on_start("novel-1")

    assert decision.next_stage == "completed"
    assert decision.reason == "completed"


# ── 审阅闸门上挂着已终止的 invocation：不能继续空等 ──────────────────────────

def _seed_paused_novel(db, *, chapter_numbers=(1,)):
    db.execute(
        "INSERT INTO novels (id, current_stage, autopilot_status) "
        "VALUES ('novel-1', 'paused_for_review', 'running')"
    )
    for number in chapter_numbers:
        db.execute(
            "INSERT INTO chapters (id, novel_id, number, status, content) "
            "VALUES (?, 'novel-1', ?, 'draft', '半章')",
            (f"c{number}", number),
        )
    db.execute(
        "INSERT INTO story_nodes (id, novel_id, number, node_type) VALUES ('sn-1', 'novel-1', 1, 'chapter')"
    )


def _seed_invocation(db, *, session_id, operation, status, chapter_number, updated_at="2026-12-12 11:23:52"):
    db.execute(
        "INSERT INTO ai_invocation_sessions (id, operation, status, context_json, updated_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (
            session_id,
            operation,
            status,
            json.dumps({"novel_id": "novel-1", "chapter_number": chapter_number}, ensure_ascii=False),
            updated_at,
        ),
    )


def test_paused_review_retries_audit_after_failed_invocation():
    """审计调用超时判 failed 后必须重试审计，而不是刷「保持等待 status=failed」。"""
    db = _Db()
    _seed_paused_novel(db)
    _seed_invocation(db, session_id="s1", operation="autopilot.chapter.audit", status="failed", chapter_number=1)

    decision = AutopilotRecoveryPolicy(db).decide_on_daemon_tick(_Novel("novel-1"))

    assert decision.next_stage == "auditing"
    assert decision.chapter_number == 1
    assert decision.reason == "retry_terminal_invocation"
    assert decision.clear_pending_invocation is True


def test_paused_review_retries_writing_after_failed_invocation():
    db = _Db()
    _seed_paused_novel(db)
    _seed_invocation(db, session_id="s1", operation="autopilot.prose.from_script", status="failed", chapter_number=1)

    decision = AutopilotRecoveryPolicy(db).decide_on_daemon_tick(_Novel("novel-1"))

    assert decision.next_stage == "writing"
    assert decision.reason == "retry_terminal_invocation"


def test_paused_review_treats_cancelled_as_terminal():
    db = _Db()
    _seed_paused_novel(db)
    _seed_invocation(db, session_id="s1", operation="autopilot.chapter.audit", status="cancelled", chapter_number=1)

    decision = AutopilotRecoveryPolicy(db).decide_on_daemon_tick(_Novel("novel-1"))

    assert decision.reason == "retry_terminal_invocation"


def test_paused_review_skips_chapter_after_retries_exhausted():
    """同一章同一操作连续失败到上限：跳过该章继续往下写，不能把整本书卡死。"""
    db = _Db()
    _seed_paused_novel(db, chapter_numbers=(1, 2))
    _seed_invocation(db, session_id="s1", operation="autopilot.chapter.audit", status="failed", chapter_number=1)
    _seed_invocation(
        db, session_id="s2", operation="autopilot.chapter.audit", status="failed",
        chapter_number=1, updated_at="2026-12-12 11:28:53",
    )

    decision = AutopilotRecoveryPolicy(db).decide_on_daemon_tick(_Novel("novel-1"))

    assert decision.reason == "skip_terminal_invocation"
    assert decision.next_stage == "writing"
    assert decision.clear_pending_invocation is True


def test_paused_review_does_not_rewind_to_stale_failed_chapter():
    """失败会话挂的章节已经写完：只能按当前进度重开，不能倒回上一章。"""
    db = _Db()
    _seed_paused_novel(db, chapter_numbers=(2,))
    db.execute("UPDATE chapters SET status = 'completed' WHERE number = 1")
    db.execute(
        "INSERT INTO story_nodes (id, novel_id, number, node_type) VALUES ('sn-2', 'novel-1', 2, 'chapter')"
    )
    _seed_invocation(db, session_id="s1", operation="autopilot.chapter.audit", status="failed", chapter_number=1)

    decision = AutopilotRecoveryPolicy(db).decide_on_daemon_tick(_Novel("novel-1"))

    assert decision.reason == "skip_terminal_invocation"
    assert decision.chapter_number == 2
    assert decision.next_stage == "writing"


def test_paused_review_waits_when_invocation_is_blocked():
    """blocked 可能是在等人工作决定，不能当成终态处理。"""
    db = _Db()
    _seed_paused_novel(db)
    _seed_invocation(db, session_id="s1", operation="autopilot.chapter.audit", status="blocked", chapter_number=1)

    decision = AutopilotRecoveryPolicy(db).decide_on_daemon_tick(_Novel("novel-1"))

    assert decision.reason == "paused_for_review_preserved"
    assert decision.clear_pending_invocation is False


def test_paused_review_respects_human_decision_on_failed_invocation():
    db = _Db()
    _seed_paused_novel(db)
    _seed_invocation(db, session_id="s1", operation="autopilot.chapter.audit", status="failed", chapter_number=1)
    db.execute(
        "INSERT INTO ai_adoption_decisions (id, session_id, accepted_by) VALUES ('d1', 's1', 'samson')"
    )

    decision = AutopilotRecoveryPolicy(db).decide_on_daemon_tick(_Novel("novel-1"))

    assert decision.reason == "paused_for_review_preserved"


class _Novel:
    """decide_on_daemon_tick 只从 novel 上取 id，其余一律回库查。"""

    def __init__(self, novel_id: str):
        self.novel_id = type("_Id", (), {"value": novel_id})()
