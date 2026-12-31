"""Player-facing account & signup routes (P1-A): home, invite, signup, login,
logout and ``/api/me``.

Response shapes
---------------
``GET /api/home`` (public, read-only)::

    {
      "tournament_name": "微企鹅杯",
      "season": {"id", "name", "status", "periods_total", "registration_closed_at",
                 "score_lock_at", "ended_at", "ended_reason", "league_url",
                 "created_at"} | null,
      "league_url": str | null,
      "signup_open": bool,
      "signup_count": int,              # 有效报名者（registered/active 且未匿名化）
      "signup_players": [{"nickname", "willing_captain"}],  # 报名名单（仅昵称与是否进入有效话事人候选池）
      "willing_captain_count": int,     # 有效话事人候选数（报名门槛展示用）
      "invite_required": bool,          # 部署方是否配置了 INVITE_CODE
      "new_feedback_open": bool,        # 公示期内仍可新建异议/举报（顺延期仅处理已有反馈）
      "settled_periods": int,           # 本赛季已结算期次数（首页终态文案区分有无记录）
      "period": {"id", "period_no", "status", "depart_epoch",
                 "clear_epoch", "draft_epoch",
                 "boarding_count", "roster_count", "captains_present"} | null,
      "my": {"player_id", "nickname", "role": "player"|"captain",
             "willing_captain": bool, "can_edit": bool} | null,
      "todos": [{"key", "label", "href"}]
    }

``POST /api/invite``: ``{"invite": "..."}`` -> ``{"ok": true}`` (+ HttpOnly
``invite`` cookie when ``INVITE_CODE`` is configured; no cookie otherwise).
``POST /api/signup``: validated signup form -> ``{"ok": true}`` +
``player_session`` cookie.  ``POST /api/login``: ``{"nickname", "password"}``
-> ``{"ok": true}`` + cookie.  ``POST /api/logout`` -> ``{"ok": true}``.
``GET /api/me``: own profile (incl. ``steam_friend_code``, ``allies``,
``rivals``, ``allies_detail``, ``rivals_detail``, ``can_edit``, ``role``,
``season_status``); ``allies`` / ``rivals`` are the player's own entered Steam
friend codes; ``*_detail`` pairs each code with the registered player's
current nickname (``null`` when not an eligible registrant) for display.
``PUT /api/me``:
partial update of the same fields (``nickname`` immutable; ``password``
optional; relations replaced per provided kind; Steam friend code must stay
unique among eligible players) -> ``{"ok": true}`` without echoing whether
relation codes matched.

Write endpoints call ``touch_player_session`` when the remaining session TTL
is < 3 days; read-only GET endpoints never write to the database.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request, Response
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app import clock, config, db, session
from app.services import audit, players, queries, season as season_service

router = APIRouter(tags=["player-account"])

# ---- rate-limit thresholds (dev-plan §6) ----
INVITE_IP_LIMIT = 30
INVITE_IP_WINDOW_MS = 60_000
SIGNUP_FAIL_IP_LIMIT = 30
SIGNUP_FAIL_IP_WINDOW_MS = 60 * 60 * 1000
LOGIN_IP_ATTEMPT_LIMIT = 60
LOGIN_IP_ATTEMPT_WINDOW_MS = 60_000
LOGIN_FAIL_LIMIT = 10
LOGIN_FAIL_WINDOW_MS = 15 * 60 * 1000
ME_UPDATE_PLAYER_LIMIT = 10
ME_UPDATE_PLAYER_WINDOW_MS = 60_000

_PLAYER_UPDATE_COLUMNS = (
    "mmr",
    "positions",
    "intro",
    "steam_friend_code",
    "willing_captain",
    "password_hash",
)

_DUMMY_PASSWORD_HASH: str | None = None


def _error(status_code: int, detail: str, code: str) -> HTTPException:
    return HTTPException(status_code=status_code, detail={"detail": detail, "code": code})


def _require_json_object(payload: Any) -> dict[str, Any]:
    if payload is None:
        raise _error(400, "请求体不能为空", "validation_error")
    if not isinstance(payload, dict):
        raise _error(400, "请求体必须是 JSON 对象", "validation_error")
    return payload


def _dummy_password_hash() -> str:
    """A throwaway hash so unknown-nickname logins do comparable scrypt work."""
    global _DUMMY_PASSWORD_HASH
    if _DUMMY_PASSWORD_HASH is None:
        _DUMMY_PASSWORD_HASH = players.hash_password("dummy-timing-equalization")
    return _DUMMY_PASSWORD_HASH


def _record_rate_event_safely(bucket: str, key_hash: str, now_ms: int) -> None:
    """Bookkeeping write that must never mask the real request error."""
    try:
        with db.write_connect() as conn:
            players.record_rate_limit_event(conn, bucket, key_hash, now_ms=now_ms)
    except Exception:  # pragma: no cover - defensive
        pass


def _require_registration_open(conn) -> dict[str, Any]:
    season = players.latest_season(conn)
    if not players.registration_is_open(season):
        raise _error(409, "赛季已结束或尚未开放，不能报名", "state_conflict")
    return season


def _check_invite(request: Request, data: dict[str, Any]) -> None:
    """Enforce ``INVITE_CODE`` when configured: cookie or body code must match."""
    expected = config.invite_code()
    if not expected:
        return
    candidates: list[str] = []
    cookie_value = request.cookies.get(session.INVITE_COOKIE)
    if cookie_value:
        candidates.append(cookie_value)
    for key in ("invite_code", "invite"):
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            candidates.append(value.strip())
    if any(session.invite_matches(candidate, expected) for candidate in candidates):
        return
    raise _error(403, "邀请码不正确或已失效，请重新填写邀请码", "forbidden")


# ---------------------------------------------------------------------------
# GET /api/home
# ---------------------------------------------------------------------------


def _current_period_summary(conn, season_id: int | None) -> dict[str, Any] | None:
    if season_id is None:
        return None
    row = conn.execute(
        text(
            "SELECT id, period_no, status, depart_epoch, "
            "       clear_epoch, draft_epoch "
            "  FROM periods WHERE season_id = :season_id "
            " ORDER BY period_no DESC, id DESC LIMIT 1"
        ),
        {"season_id": int(season_id)},
    ).mappings().first()
    if row is None:
        return None
    summary = dict(row)
    period_id = int(summary["id"])
    summary["boarding_count"] = int(
        conn.execute(
            text(
                "SELECT COUNT(*) FROM boardings "
                " WHERE period_id = :period_id AND status = 'on'"
            ),
            {"period_id": period_id},
        ).scalar_one()
    )
    summary["roster_count"] = int(
        conn.execute(
            text("SELECT COUNT(*) FROM period_roster WHERE period_id = :period_id"),
            {"period_id": period_id},
        ).scalar_one()
    )
    summary["captains_present"] = int(
        conn.execute(
            text(
                "SELECT COUNT(*) FROM period_captain_presence "
                " WHERE period_id = :period_id AND present = 1"
            ),
            {"period_id": period_id},
        ).scalar_one()
    )
    return summary


def _settled_period_count(conn, season_id: int | None) -> int:
    if season_id is None:
        return 0
    return int(
        conn.execute(
            text(
                "SELECT COUNT(*) FROM periods "
                " WHERE season_id = :season_id AND status = 'settled'"
            ),
            {"season_id": int(season_id)},
        ).scalar_one()
    )


def _build_todos(
    season: dict[str, Any] | None, my: dict[str, Any] | None, signup_open: bool
) -> list[dict[str, str]]:
    status = season.get("status") if season else None
    todos: list[dict[str, str]] = []
    if my is None:
        if signup_open:
            todos.append({"key": "signup", "label": "报名参赛", "href": "/signup"})
        todos.append({"key": "login", "label": "已有账号？登录", "href": "/login"})
        return todos
    todos.append(
        {
            "key": "me",
            "label": "查看/修改我的报名" if signup_open else "我的报名",
            "href": "/me",
        }
    )
    if status in ("score_public", "score_locked"):
        todos.append({"key": "scoreboard", "label": "分数公示与异议", "href": "/scoreboard"})
    if status == "captain_vote":
        todos.append({"key": "vote", "label": "投票选话事人", "href": "/vote"})
    if status in ("captains_set", "ongoing"):
        todos.append({"key": "period", "label": "本期名单", "href": "/period"})
    return todos


@router.get("/api/home")
def get_home(request: Request) -> dict[str, Any]:
    """Public lobby summary; ``my`` is filled from the session cookie if logged in."""
    now_ms = clock.now_ms()
    with db.connect() as conn:
        if season_service.is_lazy_lock_due(conn, now_ms=now_ms):
            with db.write_tx(conn) as tx:
                season_service.lock_if_due(tx, now_ms=now_ms)
        season = players.latest_season(conn)
        season_id = int(season["id"]) if season else None
        registered_rows = queries.eligible_registered_players(conn, season_id or 0)
        signup_count = len(registered_rows)
        # Candidates/counts use the initial roster snapshot ∩ current valid
        # identities; post-lock signups remain visible in the season total but
        # are not marked as candidates.
        candidate_rows = (
            season_service.initial_vote_candidate_players(conn, season)
            if season_id
            else []
        )
        candidate_ids = {int(row["id"]) for row in candidate_rows}
        initial_registered_rows = (
            season_service.initial_vote_registered_players(conn, season)
            if season_id
            else []
        )
        initial_registered_ids = {int(row["id"]) for row in initial_registered_rows}
        snapshot_ids = (
            season_service.initial_vote_snapshot_ids(conn, season)
            if season_id
            else None
        )
        initial_registered_count = len(initial_registered_rows)
        late_signup_count = (
            sum(
                1
                for row in registered_rows
                if int(row["id"]) not in initial_registered_ids
            )
            if snapshot_ids is not None
            else 0
        )
        signup_players = [
            {
                "nickname": row["nickname"],
                "willing_captain": int(row["id"]) in candidate_ids,
            }
            for row in registered_rows
        ]
        willing_captain_count = len(candidate_rows)
        period = _current_period_summary(conn, season_id)
        me = session.optional_player(conn, request)
        signup_open = players.registration_is_open(season)
        my: dict[str, Any] | None = None
        if me is not None:
            me_in_initial = (
                snapshot_ids is None
                or int(me["id"]) in snapshot_ids[0]
            )
            my = {
                "player_id": me["id"],
                "nickname": me["nickname"],
                "role": players.player_role(conn, season_id, me["id"]),
                "willing_captain": bool(me.get("willing_captain")),
                "can_edit": signup_open,
                "in_initial_roster": bool(me_in_initial),
            }
        return {
            "tournament_name": config.tournament_name(),
            "season": season,
            "league_url": season.get("league_url") if season else None,
            "signup_open": signup_open,
            "signup_count": signup_count,
            "season_signup_count": signup_count,
            "initial_registered_count": initial_registered_count,
            "late_signup_count": late_signup_count,
            "signup_players": signup_players,
            "willing_captain_count": willing_captain_count,
            "score_lock_at": season.get("score_lock_at") if season else None,
            "score_lock_remaining_ms": season_service._remaining_lock_ms(season, now_ms),
            "invite_required": config.invite_code() is not None,
            "new_feedback_open": season_service.is_new_feedback_open(season, now_ms),
            "settled_periods": _settled_period_count(conn, season_id),
            "period": period,
            "my": my,
            "todos": _build_todos(season, my, signup_open),
        }


# ---------------------------------------------------------------------------
# POST /api/invite
# ---------------------------------------------------------------------------


@router.post("/api/invite")
def post_invite(
    request: Request,
    response: Response,
    payload: Any = Body(default=None),
) -> dict[str, bool]:
    """Validate the invite code and set the HttpOnly ``invite`` cookie."""
    players.enforce_same_origin(request)
    if payload is None:
        data: dict[str, Any] = {}
    elif isinstance(payload, dict):
        data = payload
    else:
        raise _error(400, "请求体必须是 JSON 对象", "validation_error")

    expected = config.invite_code()
    if not expected:
        # No invite gate configured: success without setting a cookie or
        # consuming the invite rate-limit budget.
        return {"ok": True}

    now_ms = clock.now_ms()
    ip_hash = players.hash_ip(players.client_ip(request))
    with db.write_connect() as conn:
        if players.rate_limit_check(
            conn,
            "invite_ip",
            ip_hash,
            limit=INVITE_IP_LIMIT,
            window_ms=INVITE_IP_WINDOW_MS,
            now_ms=now_ms,
        ):
            raise _error(429, "请求过于频繁，请稍后再试", "rate_limited")

    raw = data.get("invite")
    if raw is None:
        raw = data.get("invite_code")
    if not isinstance(raw, str) or not raw.strip():
        raise _error(400, "请填写邀请码", "validation_error")
    submitted = raw.strip()
    if not session.invite_matches(submitted, expected):
        raise _error(403, "邀请码不正确或已失效，请重新填写邀请码", "forbidden")
    session.set_session_cookie(
        response,
        session.INVITE_COOKIE,
        submitted,
        session.INVITE_COOKIE_TTL_SECONDS,
    )
    return {"ok": True}


# ---------------------------------------------------------------------------
# POST /api/signup
# ---------------------------------------------------------------------------


@router.post("/api/signup")
def post_signup(
    request: Request,
    response: Response,
    payload: Any = Body(default=None),
) -> dict[str, bool]:
    """Create a player + relations + session in one write transaction."""
    players.enforce_same_origin(request)
    data = _require_json_object(payload)
    now_ms = clock.now_ms()
    ip_hash = players.hash_ip(players.client_ip(request))
    failure_recorded = False

    def _record_failure() -> None:
        nonlocal failure_recorded
        if not failure_recorded:
            failure_recorded = True
            _record_rate_event_safely("signup_fail_ip", ip_hash, now_ms)

    try:
        with db.connect() as conn:
            if (
                players.count_rate_limit_events(
                    conn,
                    "signup_fail_ip",
                    ip_hash,
                    window_ms=SIGNUP_FAIL_IP_WINDOW_MS,
                    now_ms=now_ms,
                )
                >= SIGNUP_FAIL_IP_LIMIT
            ):
                raise _error(429, "报名失败次数过多，请稍后再试", "rate_limited")
            _require_registration_open(conn)

        _check_invite(request, data)

        try:
            validated = players.validate_signup_payload(data)
        except players.PlayerValidationError as exc:
            raise _error(400, str(exc), "validation_error")

        # Hash outside the SQLite write lock (scrypt is intentionally slow).
        password_hash = players.hash_password(validated["password"])
        now_db = clock.db_now()

        try:
            with db.write_connect() as conn:
                _require_registration_open(conn)
                duplicate = conn.execute(
                    text("SELECT 1 FROM players WHERE nickname = :nickname"),
                    {"nickname": validated["nickname"]},
                ).first()
                if duplicate is not None:
                    raise _error(409, "该昵称已被使用，请换一个", "state_conflict")
                if players.nickname_was_deleted(conn, validated["nickname"]):
                    raise _error(409, "该昵称已被使用，请换一个", "state_conflict")
                if players.steam_friend_code_in_use(
                    conn, validated["steam_friend_code"]
                ):
                    raise _error(
                        409,
                        "该 Steam 好友代码已被其他选手使用",
                        "state_conflict",
                    )
                player_id = int(
                    conn.execute(
                        text(
                            "INSERT INTO players "
                            "  (nickname, password_hash, mmr, steam_friend_code, positions, "
                            "   intro, willing_captain, signup_ip_hash, needs_review, status, "
                            "   created_at, updated_at) "
                            "VALUES (:nickname, :password_hash, :mmr, :steam_friend_code, "
                            "        :positions, :intro, :willing_captain, :signup_ip_hash, 0, "
                            "        'registered', :created_at, :updated_at) "
                            "RETURNING id"
                        ),
                        {
                            "nickname": validated["nickname"],
                            "password_hash": password_hash,
                            "mmr": validated["mmr"],
                            "steam_friend_code": validated["steam_friend_code"],
                            "positions": validated["positions"],
                            "intro": validated["intro"],
                            "willing_captain": validated["willing_captain"],
                            "signup_ip_hash": ip_hash,
                            "created_at": now_db,
                            "updated_at": now_db,
                        },
                    ).scalar_one()
                )
                players.replace_player_relations(
                    conn,
                    player_id,
                    allies=validated["allies"],
                    rivals=validated["rivals"],
                    now=now_db,
                )
                audit.write_audit(
                    conn,
                    "player",
                    player_id,
                    "player_relations_signup",
                    "player",
                    player_id,
                    {
                        "allies_count": len(validated["allies"]),
                        "rivals_count": len(validated["rivals"]),
                    },
                    created_at=now_db,
                )
                token = session.issue_player_session(conn, player_id, now_ms=now_ms)
        except IntegrityError:
            # Concurrent duplicate nickname (PG race or other unique constraint).
            raise _error(409, "该昵称已被使用，请换一个", "state_conflict")
    except HTTPException as exc:
        if exc.status_code in (400, 403, 409):
            _record_failure()
        raise

    session.set_session_cookie(
        response,
        session.PLAYER_SESSION_COOKIE,
        token,
        session.PLAYER_SESSION_TTL_SECONDS,
    )
    return {"ok": True}


# ---------------------------------------------------------------------------
# POST /api/login
# ---------------------------------------------------------------------------


@router.post("/api/login")
def post_login(
    request: Request,
    response: Response,
    payload: Any = Body(default=None),
) -> dict[str, bool]:
    """Nickname + password login; issues a fresh ``player_session`` cookie."""
    players.enforce_same_origin(request)
    data = _require_json_object(payload)
    raw_nickname = data.get("nickname")
    raw_password = data.get("password")
    if not isinstance(raw_nickname, str) or not raw_nickname.strip():
        raise _error(400, "请填写参赛昵称和登录密码", "validation_error")
    if not isinstance(raw_password, str) or raw_password == "":
        raise _error(400, "请填写参赛昵称和登录密码", "validation_error")
    nickname = players.clean(raw_nickname)
    if not nickname:
        raise _error(400, "请填写参赛昵称和登录密码", "validation_error")

    now_ms = clock.now_ms()
    ip_hash = players.hash_ip(players.client_ip(request))
    nickname_hash = players.hash_key("nickname", nickname)

    # IP-wide attempt cap (60/min) — recorded for every attempt.
    with db.write_connect() as conn:
        if players.rate_limit_check(
            conn,
            "login_ip",
            ip_hash,
            limit=LOGIN_IP_ATTEMPT_LIMIT,
            window_ms=LOGIN_IP_ATTEMPT_WINDOW_MS,
            now_ms=now_ms,
        ):
            raise _error(429, "操作过于频繁，请稍后再试", "rate_limited")

    # Failure limits: same IP or same nickname, 10 failures / 15 min.
    with db.connect() as conn:
        ip_failures = players.count_rate_limit_events(
            conn,
            "login_fail_ip",
            ip_hash,
            window_ms=LOGIN_FAIL_WINDOW_MS,
            now_ms=now_ms,
        )
        nickname_failures = players.count_rate_limit_events(
            conn,
            "login_fail_nick",
            nickname_hash,
            window_ms=LOGIN_FAIL_WINDOW_MS,
            now_ms=now_ms,
        )
        if ip_failures >= LOGIN_FAIL_LIMIT or nickname_failures >= LOGIN_FAIL_LIMIT:
            raise _error(429, "登录失败次数过多，请 15 分钟后再试", "rate_limited")
        row = conn.execute(
            text(
                "SELECT id, nickname, password_hash, status, anonymized_at "
                "  FROM players WHERE nickname = :nickname"
            ),
            {"nickname": nickname},
        ).mappings().first()

    valid = False
    if (
        row is not None
        and row["status"] in ("registered", "active")
        and row["anonymized_at"] in (None, "")
        and row["password_hash"]
    ):
        valid = players.verify_password(raw_password, row["password_hash"])
    else:
        # Equalize timing for unknown / disabled accounts.
        players.verify_password(raw_password, _dummy_password_hash())

    if not valid:
        with db.write_connect() as conn:
            players.record_rate_limit_event(
                conn, "login_fail_ip", ip_hash, now_ms=now_ms
            )
            players.record_rate_limit_event(
                conn, "login_fail_nick", nickname_hash, now_ms=now_ms
            )
        raise _error(401, "昵称或密码错误", "unauthorized")

    player_id = int(row["id"])
    with db.write_connect() as conn:
        # Successful login clears this IP/nickname failure counters.
        conn.execute(
            text(
                "DELETE FROM rate_limit_events "
                " WHERE (bucket = 'login_fail_ip' AND key_hash = :ip_hash) "
                "    OR (bucket = 'login_fail_nick' AND key_hash = :nickname_hash)"
            ),
            {"ip_hash": ip_hash, "nickname_hash": nickname_hash},
        )
        conn.execute(
            text(
                "DELETE FROM player_sessions "
                " WHERE player_id = :player_id AND expires_at <= :now_sec"
            ),
            {"player_id": player_id, "now_sec": now_ms // 1000},
        )
        token = session.issue_player_session(conn, player_id, now_ms=now_ms)

    session.set_session_cookie(
        response,
        session.PLAYER_SESSION_COOKIE,
        token,
        session.PLAYER_SESSION_TTL_SECONDS,
    )
    return {"ok": True}


# ---------------------------------------------------------------------------
# POST /api/logout
# ---------------------------------------------------------------------------


@router.post("/api/logout")
def post_logout(request: Request, response: Response) -> dict[str, bool]:
    """Delete the current player session row and clear the cookie.

    Idempotent per prompt: requires a valid session (401 otherwise).
    """
    players.enforce_same_origin(request)
    token = request.cookies.get(session.PLAYER_SESSION_COOKIE)
    with db.write_connect() as conn:
        session.require_player(conn, request)
        if token:
            conn.execute(
                text("DELETE FROM player_sessions WHERE token_hash = :token_hash"),
                {"token_hash": session.digest(token)},
            )
    session.clear_session_cookie(response, session.PLAYER_SESSION_COOKIE)
    return {"ok": True}


# ---------------------------------------------------------------------------
# GET / PUT /api/me
# ---------------------------------------------------------------------------


@router.get("/api/me")
def get_me(request: Request) -> dict[str, Any]:
    """Return the authenticated player's own profile and relation inputs.

    Strictly read-only (no sliding renewal writes on GET).
    """
    with db.connect() as conn:
        player = session.require_player(conn, request)
        season = players.latest_season(conn)
        relations = players.load_player_relations(conn, player["id"])
        relation_details = players.load_relation_details(
            conn, player["id"], relations=relations
        )
        can_edit = players.registration_is_open(season)
        role = players.player_role(
            conn, season["id"] if season else None, player["id"]
        )
        snapshot_ids = (
            season_service.initial_vote_snapshot_ids(conn, season)
            if season is not None
            else None
        )
        in_initial_roster = (
            snapshot_ids is None
            or int(player["id"]) in snapshot_ids[0]
        )
        return players.serialize_me(
            player,
            relations=relations,
            relation_details=relation_details,
            can_edit=can_edit,
            role=role,
            season_status=season.get("status") if season else None,
            in_initial_roster=in_initial_roster,
        )


def _validate_me_update(
    data: dict[str, Any],
    player: dict[str, Any],
    current_relations: dict[str, list[str]],
) -> tuple[dict[str, Any], dict[str, list[str] | None]]:
    """Validate a partial ``PUT /api/me`` payload.

    Returns ``(column_updates, relation_updates)``; relation kinds that were
    not provided map to ``None`` (leave untouched).  Relation inputs are
    Steam friend codes; self-checks compare against the new Steam code when
    provided, else the stored one.
    """
    updates: dict[str, Any] = {}
    if "nickname" in data:
        candidate = players.clean_nickname(data.get("nickname"))
        if candidate != player["nickname"]:
            raise players.PlayerValidationError("参赛昵称不可修改")
    if "mmr" in data:
        updates["mmr"] = players.validate_mmr(data.get("mmr"))
    if "positions" in data:
        updates["positions"] = players.validate_positions(data.get("positions"))
    if "intro" in data:
        updates["intro"] = players.validate_intro(data.get("intro"))
    if "steam_friend_code" in data:
        updates["steam_friend_code"] = players.validate_steam_friend_code(
            data.get("steam_friend_code")
        )
    if "willing_captain" in data:
        updates["willing_captain"] = players.validate_willing_captain(
            data.get("willing_captain")
        )
    password_value = data.get("password")
    password_confirm_value = data.get("password_confirm")
    if password_value not in (None, ""):
        validated_password = players.validate_password(password_value)
        players.validate_password_confirm(validated_password, password_confirm_value)
        updates["password_hash"] = players.hash_password(validated_password)
    elif password_confirm_value not in (None, ""):
        raise players.PlayerValidationError("请填写新的登录密码")

    own_steam_code = updates.get(
        "steam_friend_code", player.get("steam_friend_code")
    )
    relation_updates: dict[str, list[str] | None] = {"allies": None, "rivals": None}
    if "allies" in data or "rivals" in data:
        allies_raw = (
            data.get("allies")
            if "allies" in data
            else current_relations.get("allies", [])
        )
        rivals_raw = (
            data.get("rivals")
            if "rivals" in data
            else current_relations.get("rivals", [])
        )
        allies = players.validate_relation_steam_ids(
            allies_raw, kind="ally", own_steam_code=own_steam_code
        )
        rivals = players.validate_relation_steam_ids(
            rivals_raw,
            kind="rival",
            own_steam_code=own_steam_code,
            forbidden=allies,
        )
        if "allies" in data:
            relation_updates["allies"] = allies
        if "rivals" in data:
            relation_updates["rivals"] = rivals
    if "steam_friend_code" in updates:
        effective_allies = (
            relation_updates["allies"]
            if relation_updates["allies"] is not None
            else current_relations.get("allies", [])
        )
        effective_rivals = (
            relation_updates["rivals"]
            if relation_updates["rivals"] is not None
            else current_relations.get("rivals", [])
        )
        if own_steam_code in effective_allies or own_steam_code in effective_rivals:
            raise players.PlayerValidationError("不能把自己填为战友或宿敌")
    return updates, relation_updates


def _enforce_profile_field_locks(
    season: dict[str, Any] | None,
    updates: dict[str, Any],
    player: dict[str, Any],
) -> None:
    """P9: registration stays open, but some fields lock at initial roster lock.

    - MMR: editable only before the initial roster lock (score publication).
    - willing_captain: editable only before the initial roster lock; after the
      lock the candidate pool is fixed for the initial vote.
    Sending the unchanged value is allowed (forms post all fields).
    """
    if not players.initial_roster_locked(season):
        return
    if "mmr" in updates and updates["mmr"] != player.get("mmr"):
        raise _error(
            409,
            "首轮名单已锁定，天梯分不可自行修改（公示期异议请走分数异议流程）",
            "state_conflict",
        )
    if "willing_captain" in updates and bool(updates["willing_captain"]) != bool(
        player.get("willing_captain")
    ):
        raise _error(
            409,
            "首轮名单已锁定，不能再修改是否愿意当话事人",
            "state_conflict",
        )


@router.put("/api/me")
def put_me(
    request: Request,
    response: Response,
    payload: Any = Body(default=None),
) -> dict[str, bool]:
    """Update own profile while the season is active.

    P9: registration stays open all season; MMR and willing_captain lock once
    the initial roster is locked.  Accepts any subset of signup fields;
    ``nickname`` is immutable, an empty or omitted ``password`` leaves it
    unchanged, ``allies``/``rivals`` replace the provided kind, and no
    relation-match status is echoed.  Also performs sliding session renewal
    when the remaining TTL is < 3 days.
    """
    players.enforce_same_origin(request)
    data = _require_json_object(payload)
    now_ms = clock.now_ms()
    token = request.cookies.get(session.PLAYER_SESSION_COOKIE)

    with db.connect() as conn:
        player = session.require_player(conn, request)
        player_key = players.hash_key("player", player["id"])
        if (
            players.count_rate_limit_events(
                conn,
                "me_update_player",
                player_key,
                window_ms=ME_UPDATE_PLAYER_WINDOW_MS,
                now_ms=now_ms,
            )
            >= ME_UPDATE_PLAYER_LIMIT
        ):
            raise _error(429, "操作过于频繁，请稍后再试", "rate_limited")
        season = players.latest_season(conn)
        if not players.registration_is_open(season):
            raise _error(409, "赛季已结束或尚未开放，报名资料不可修改", "state_conflict")
        current_relations = players.load_player_relations(conn, player["id"])
        try:
            updates, relation_updates = _validate_me_update(
                data, player, current_relations
            )
        except players.PlayerValidationError as exc:
            raise _error(400, str(exc), "validation_error")
        _enforce_profile_field_locks(season, updates, player)

        now_db = clock.db_now()
        renewed = False
        with db.write_tx(conn):
            # Re-check under the write lock (initial lock may race).
            locked_season = players.latest_season(conn)
            if not players.registration_is_open(locked_season):
                raise _error(409, "赛季已结束或尚未开放，报名资料不可修改", "state_conflict")
            fresh_row = conn.execute(
                text(
                    "SELECT id, nickname, mmr, steam_friend_code, positions, intro, "
                    "       willing_captain, status, anonymized_at, created_at, updated_at "
                    "  FROM players WHERE id = :pid"
                ),
                {"pid": int(player["id"])},
            ).mappings().first()
            if fresh_row is not None:
                _enforce_profile_field_locks(locked_season, updates, dict(fresh_row))
            if (
                "steam_friend_code" in updates
                and players.steam_friend_code_in_use(
                    conn,
                    updates["steam_friend_code"],
                    exclude_player_id=int(player["id"]),
                )
            ):
                raise _error(
                    409,
                    "该 Steam 好友代码已被其他选手使用",
                    "state_conflict",
                )
            players.record_rate_limit_event(
                conn, "me_update_player", player_key, now_ms=now_ms
            )
            if updates:
                columns = [col for col in _PLAYER_UPDATE_COLUMNS if col in updates]
                assignments = ", ".join(f"{col} = :{col}" for col in columns)
                params: dict[str, Any] = {col: updates[col] for col in columns}
                params["player_id"] = int(player["id"])
                params["updated_at"] = now_db
                conn.execute(
                    text(
                        f"UPDATE players SET {assignments}, updated_at = :updated_at "
                        " WHERE id = :player_id"
                    ),
                    params,
                )
            if (
                relation_updates["allies"] is not None
                or relation_updates["rivals"] is not None
            ):
                players.replace_player_relations(
                    conn,
                    player["id"],
                    allies=relation_updates["allies"],
                    rivals=relation_updates["rivals"],
                    now=now_db,
                )
                audit.write_audit(
                    conn,
                    "player",
                    int(player["id"]),
                    "player_relations_update",
                    "player",
                    int(player["id"]),
                    {
                        "allies_count": (
                            None
                            if relation_updates["allies"] is None
                            else len(relation_updates["allies"])
                        ),
                        "rivals_count": (
                            None
                            if relation_updates["rivals"] is None
                            else len(relation_updates["rivals"])
                        ),
                    },
                    created_at=now_db,
                )
            if token:
                expires_at = int(player.get("session_expires_at") or 0)
                remaining = expires_at - (now_ms // 1000)
                if 0 < remaining < session.PLAYER_SESSION_RENEW_WINDOW_SECONDS:
                    session.touch_player_session(conn, token, now_ms=now_ms)
                    renewed = True

    if renewed:
        session.set_session_cookie(
            response,
            session.PLAYER_SESSION_COOKIE,
            token,
            session.PLAYER_SESSION_TTL_SECONDS,
        )
    return {"ok": True}
