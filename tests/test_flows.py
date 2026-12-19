"""Exercise the public API with a temporary SQLite file or an isolated PostgreSQL schema."""

import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import httpx
import psycopg
from fastapi.testclient import TestClient
from psycopg import sql
from sqlalchemy import text
from sqlalchemy.engine import make_url

from app import config, db
from app.main import app


class TournamentFlow(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(patch.object(config, "DB_PATH", Path(tmp.name) / "cup.db"))
        self.enterContext(patch.object(config, "INVITE_CODE", "test-invite"))
        self.enterContext(patch.object(config, "SHOW_VOTES_FORCED", False))
        db_url = ""
        postgres = os.getenv("TEST_POSTGRES_URL")
        if postgres:
            # Only drop the fresh randomly named schema created by this test.
            schema = "cup_test_" + uuid4().hex
            admin = self.enterContext(psycopg.connect(postgres, autocommit=True))
            admin.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
            self.addCleanup(
                admin.execute, sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema))
            )
            db_url = (
                make_url(postgres)
                .update_query_dict({"options": "-csearch_path=" + schema})
                .render_as_string(hide_password=False)
            )
        self.enterContext(
            patch.dict(
                os.environ,
                {
                    "DATABASE_URL": db_url, "VERCEL": "", "FISH_API_KEY": "",
                    "FISH_PROVIDER": "", "FISH_DAILY_LIMIT": "1",
                },
            )
        )
        db.engine.cache_clear()
        self.addCleanup(db.engine.cache_clear)
        self.addCleanup(db.engine().dispose)
        db.init_db()
        self.client = self.enterContext(TestClient(app))

    def test_registration_recommendation_vote_and_chat(self):
        client = self.client
        self.assertEqual(client.get("/api/health").json(), {"ok": True})
        self.assertEqual(
            client.post("/api/invite", data={"invite": "test-invite"}).status_code, 200
        )
        response = client.post(
            "/api/signup", data={"nickname": "队长", "is_candidate": "1", "positions": ["1", "5"]}
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("HttpOnly", response.headers["set-cookie"])
        home = client.get("/api/home").json()
        player = home["current_player"]
        self.assertEqual(home["player_count"], 1)
        self.assertTrue(home["needs_speech"])
        self.assertNotIn("invite_code", player)
        data = {"target_id": player["id"], "reason": "我来带队"}
        self.assertEqual(client.post("/api/recommend", data=data).status_code, 200)
        self.assertEqual(client.post("/api/recommend", data=data).status_code, 409)
        candidate = client.get("/api/candidates").json()["candidates"][0]
        self.assertNotIn("vote_count", candidate)
        with TestClient(app) as second:
            self.assertEqual(
                second.post("/api/vote", data={"candidate_id": candidate["id"]}).status_code, 401
            )
            self.assertEqual(
                second.post(
                    "/api/signup",
                    data={"nickname": "队友", "invite_code": "test-invite", "want_to_beat": "队长"},
                ).status_code,
                200,
            )
        for _ in range(2):
            self.assertEqual(
                client.post("/api/vote", data={"candidate_id": candidate["id"]}).status_code, 200
            )
        with patch.object(config, "SHOW_VOTES_FORCED", True):
            wall = client.get("/api/candidates").json()
        self.assertEqual(wall["voted_candidate_id"], candidate["id"])
        self.assertEqual(wall["candidates"][0]["vote_count"], 1)
        with db.engine().connect() as conn:
            self.assertEqual(conn.scalar(text("SELECT COUNT(*) FROM grudges")), 1)

        from app.services.fish import FALLBACK_REPLY

        message = {"message": "报名人数？"}
        self.assertIn("已有 2 人报名", client.post("/api/fish/chat", json=message).json()["reply"])
        self.assertEqual(
            client.post("/api/fish/chat", json={"message": "谁夺冠了？"}).json()["reply"], FALLBACK_REPLY
        )
        upstream = httpx.Response(
            200,
            request=httpx.Request("POST", "https://model.invalid"),
            json={"choices": [{"message": {"content": "两人已报名。"}}]},
        )
        with (
            patch.dict(
                os.environ,
                {
                    "FISH_API_KEY": "test",
                    "FISH_MODEL": "test-model",
                    "FISH_BASE_URL": "https://model.invalid/v1",
                },
            ),
            patch("app.services.fish.httpx.post", return_value=upstream) as post,
        ):
            with TestClient(app) as guest:
                self.assertIn("先报名", guest.post("/api/fish/chat", json=message).json()["reply"])
            self.assertEqual(
                client.post("/api/fish/chat", json=message).json()["reply"], "两人已报名。"
            )
            self.assertIn("次数用完", client.post("/api/fish/chat", json=message).json()["reply"])
            post.assert_called_once()
            self.assertEqual(post.call_args.args[0], "https://model.invalid/v1/chat/completions")
            self.assertEqual(post.call_args.kwargs["json"]["model"], "test-model")
            self.assertNotIn("thinking", post.call_args.kwargs["json"])

    def test_signup_with_speech_and_private_invite(self):
        client = self.client
        self.assertFalse(client.get("/api/home").json()["invite_ready"])
        client.post("/api/invite", data={"invite": "bad"}).raise_for_status()
        self.assertFalse(client.get("/api/home").json()["invite_ready"])
        client.post("/api/invite", data={"invite": "test-invite"}).raise_for_status()
        self.assertTrue(client.get("/api/home").json()["invite_ready"])
        client.post("/api/signup", data={
            "nickname": "小北", "is_candidate": "1", "speech": "  一起   赢  ",
            "rank_tier": "legend", "positions": ["5", "1"], "wechat_nick": "private",
        }).raise_for_status()
        home = client.get("/api/home").json()
        self.assertFalse(home["needs_speech"])
        self.assertEqual(home["nominations"], 0)
        self.assertEqual(home["candidate_count"], 1)
        self.assertEqual(home["featured"], [{
            "id": 1, "nickname": "小北", "speech": "一起 赢",
            "rank_tier": "legend", "positions": "1,5",
        }])
        self.assertNotIn("test-invite", str(home))
        self.assertTrue(client.get("/api/recommend").json()["players"][0]["recommended"])
        with db.engine().begin() as conn:
            conn.execute(text("UPDATE players SET status = 'withdrawn'"))
        self.assertFalse(client.get("/api/home").json()["featured"])
        with TestClient(app) as voter:
            voter.post("/api/signup", data={"nickname": "小南", "invite_code": "test-invite"}).raise_for_status()
            self.assertEqual(voter.post("/api/vote", data={"candidate_id": 1}).status_code, 400)

    def test_nomination_prompt_and_hidden_votes(self):
        def register(client, nick):
            client.post("/api/signup", data={"nickname": nick, "invite_code": "test-invite"}).raise_for_status()
            return client.get("/api/home").json()["current_player"]["id"]

        first = register(self.client, "南风")
        with TestClient(app) as other:
            second = register(other, "西风")
            payload = {"target_id": second, "reason": "指挥清楚"}
            self.client.post("/api/recommend", data=payload).raise_for_status()
            self.assertTrue(other.get("/api/home").json()["needs_speech"])
            self.assertEqual(other.get("/api/home").json()["nominations"], 1)
            self.assertEqual(self.client.get("/api/home").json()["nominations"], 0)
            self.client.post("/api/recommend", data={"target_id": first, "reason": "我先来"}).raise_for_status()
            other.post("/api/recommend", data=payload).raise_for_status()
            self.assertFalse(other.get("/api/home").json()["needs_speech"])
            before = self.client.get("/api/home").json()["featured"]
            other.post("/api/vote", data={"candidate_id": before[1]["id"]}).raise_for_status()
            self.assertEqual(self.client.get("/api/home").json()["featured"], before)
            self.assertNotIn("vote_count", before[1])
            self.assertEqual(self.client.get("/api/candidates").json()["candidates"][0]["nickname"], "南风")

    def test_local_questions_do_not_call_model(self):
        with patch("app.services.fish.httpx.post") as post:
            for question, word in [("怎么投票？", "一票"), ("试选", "虚拟"), ("比赛时间", "比赛日")]:
                reply = self.client.post("/api/fish/chat", json={"message": question}).json()["reply"]
                self.assertIn(word, reply)
            post.assert_not_called()

    def test_deepseek_with_only_an_api_key(self):
        self.client.post("/api/signup", data={"nickname": "选手", "invite_code": "test-invite"}).raise_for_status()
        endpoint = "https://api.deepseek.com/chat/completions"
        upstream = httpx.Response(
            200, request=httpx.Request("POST", endpoint),
            json={"choices": [{"message": {"content": "已收到。"}}]},
        )
        with (
            patch.dict(os.environ, {"FISH_API_KEY": "test-key"}),
            patch("app.services.fish.httpx.post", return_value=upstream) as post,
        ):
            for name in ("FISH_BASE_URL", "FISH_MODEL"):
                os.environ.pop(name, None)
            reply = self.client.post("/api/fish/chat", json={"message": "报名了吗？"})
            self.assertEqual(reply.json(), {"reply": "已收到。"})
            post.assert_called_once()
            self.assertEqual(post.call_args.args, (endpoint,))
            self.assertEqual(post.call_args.kwargs["headers"]["Authorization"], "Bearer test-key")
            self.assertEqual(post.call_args.kwargs["json"]["model"], "deepseek-flash")
            self.assertEqual(post.call_args.kwargs["json"]["thinking"], {"type": "disabled"})

    def test_responses_api_and_audit(self):
        endpoint = "https://models.example.test/v1/responses"
        model = "example-model"
        message = {"message": "比赛时间？"}
        upstream = httpx.Response(
            200, request=httpx.Request("POST", endpoint),
            json={
                "status": "completed", "model": model,
                "output": [
                    {"type": "reasoning", "summary": [{"type": "summary_text", "text": "内部推理"}]},
                    {"type": "message", "role": "assistant", "status": "completed", "content": [
                        {"type": "output_text", "text": "每晚 "},
                        {"type": "output_text", "text": "19:30。"},
                    ]},
                ],
                "usage": {"input_tokens": 345, "output_tokens": 23},
            },
        )
        with (
            patch.dict(os.environ, {
                "FISH_PROVIDER": "responses", "FISH_API_KEY": "test-key",
                "FISH_RESPONSES_BASE_URL": "https://models.example.test/v1", "FISH_RESPONSES_MODEL": model,
                "FISH_BASE_URL": "https://stale.invalid", "FISH_MODEL": "stale",
            }),
            patch("app.services.fish.httpx.post", return_value=upstream) as post,
        ):
            self.assertIn("先报名", self.client.post("/api/fish/chat", json=message).json()["reply"])
            post.assert_not_called()
            self.client.post("/api/signup", data={"nickname": "小北", "invite_code": "test-invite"}).raise_for_status()
            reply = self.client.post("/api/fish/chat", json=message).json()
            self.assertEqual(reply, {"reply": "每晚 19:30。"})
            self.assertIn("次数用完", self.client.post("/api/fish/chat", json=message).json()["reply"])
            post.assert_called_once()
            self.assertEqual(post.call_args.args, (endpoint,))
            self.assertEqual(post.call_args.kwargs["headers"]["Authorization"], "Bearer test-key")
            payload = post.call_args.kwargs["json"]
            self.assertEqual(payload["model"], model)
            self.assertFalse(payload["stream"])
            self.assertFalse(payload["store"])
            self.assertEqual(payload["max_output_tokens"], config.cfg("agent", "max_tokens"))
            self.assertTrue({"messages", "max_tokens", "thinking"}.isdisjoint(payload))
            system, user = payload["input"]
            self.assertEqual(system["role"], "system")
            for fact in ("已报名 1 人", "19:30", "每人一票", "试选"):
                self.assertIn(fact, system["content"])
            self.assertEqual(user, {"role": "user", "content": message["message"]})
        with db.engine().connect() as conn:
            row = conn.execute(text("SELECT model, output, tokens_in, tokens_out, ok, prompt FROM agent_logs")).one()
            self.assertEqual(row[:5], (model, "每晚 19:30。", 345, 23, 1))
            self.assertNotIn("test-key", row.prompt)
            self.assertNotIn("内部推理", row.prompt)

    def test_responses_rejects_incomplete_and_reasoning_only(self):
        from app.services.fish import FALLBACK_REPLY

        self.client.post("/api/signup", data={"nickname": "小北", "invite_code": "test-invite"}).raise_for_status()
        partial = {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "半截"}]}
        cases = [
            {"status": "incomplete", "output": [partial]},
            {"status": "completed", "output": [{"type": "reasoning", "summary": []}]},
            {"status": "failed", "error": {"message": "upstream error"}},
        ]
        with (
            patch.dict(os.environ, {
                "FISH_PROVIDER": "responses", "FISH_API_KEY": "test-key", "FISH_DAILY_LIMIT": str(len(cases)),
                "FISH_RESPONSES_BASE_URL": "https://models.example.test/v1", "FISH_RESPONSES_MODEL": "example-model",
            }),
            patch("app.services.fish.httpx.post") as post,
            self.assertLogs("app.services.fish", level="WARNING"),
        ):
            for body in cases:
                with self.subTest(body=body):
                    post.return_value = httpx.Response(200, request=httpx.Request("POST", "https://test.invalid"), json=body)
                    reply = self.client.post("/api/fish/chat", json={"message": "你好"}).json()["reply"]
                    self.assertEqual(reply, FALLBACK_REPLY)
            self.assertEqual(post.call_count, len(cases))
        with db.engine().connect() as conn:
            self.assertEqual(conn.scalar(text("SELECT COUNT(*) FROM agent_logs WHERE ok = 0")), len(cases))

    def test_unknown_provider_does_not_send_key(self):
        self.client.post("/api/signup", data={"nickname": "小北", "invite_code": "test-invite"}).raise_for_status()
        with (
            patch.dict(os.environ, {"FISH_PROVIDER": "unknown-provider", "FISH_API_KEY": "test-key"}),
            patch("app.services.fish.httpx.post") as post,
            self.assertLogs("app.services.fish", level="WARNING"),
        ):
            reply = self.client.post("/api/fish/chat", json={"message": "怎么投票？"}).json()["reply"]
            self.assertIn("每人一票", reply)
            post.assert_not_called()
        with db.engine().connect() as conn:
            self.assertEqual(conn.scalar(text("SELECT COUNT(*) FROM fish_usage")), 0)

    def test_last_slot_under_concurrent_submissions(self):
        def signup(index):
            with TestClient(app, raise_server_exceptions=True) as client:
                return client.post(
                    "/api/signup",
                    data={"nickname": f"player-{index}", "invite_code": "test-invite"},
                ).status_code

        with patch.object(config, "MAX_PLAYERS", 1), ThreadPoolExecutor(max_workers=6) as workers:
            results = list(workers.map(signup, range(6)))
        self.assertEqual(sorted(results), [200, 409, 409, 409, 409, 409])
        self.assertEqual(self.client.get("/api/home").json()["player_count"], 1)
