"""SQLite 本地存储，四套互相独立：

1. 玩家简介缓存（profiles）：按"获取时间"判断有效期（默认 4 小时，可在设置里调）；
   过期后不会从数据库自动清除，仅在下一次使用时发现过期再调用 VRChat API 拉取并更新。
2. LLM 结果缓存（llm_results）：把"某段简介 + 某条规则"交给大模型得到的结果存下来，
   只要简介和规则没变就一直复用（不重复花钱）；按数量上限（默认 10000 条）淘汰最久未用的。
3. 共同好友缓存（mutual_counts / mutual_friends）：按 (Cookie 账号, 目标玩家) 存共同好友数量与列表，
   同样按获取时间判断有效期，过期后保留在库中，下次使用时发现过期再更新。
4. 相遇次数记录（encounters / encounter_visits）：记录碰到每位玩家的总次数以及在公开房
   （Public / Group Public）与私人房（其余所有实例）中分别碰到的次数，按实例访问去重，
   重启重放日志不重复计数，清空资料缓存时也不会被删除。
"""
import json
import sqlite3
import threading
import time

DEFAULT_TIMEOUT = 0.4        # SQLite 锁等待上限（秒），避免外部工具锁库时拖死 UI 线程
DEFAULT_LOCK_COOLDOWN = 3.0  # 检测到锁库后的冷却时间（秒），期间其他线程直接跳过磁盘等待


def is_sqlite_lock_error(exc):
    """判断异常是否为 SQLite 数据库被锁定 / 占用错误。"""
    if not isinstance(exc, sqlite3.OperationalError):
        return False
    msg = str(exc).lower()
    return ("locked" in msg) or ("busy" in msg)


class CacheStore:
    def __init__(self, path, timeout=DEFAULT_TIMEOUT, lock_cooldown=DEFAULT_LOCK_COOLDOWN):
        self.path = path
        self._timeout = max(0.05, float(timeout))
        self._lock_cooldown = max(0.1, float(lock_cooldown))
        self._lock = threading.RLock()
        self._conn = None
        self._mem_conn = None
        self._schema_ready = False
        self._locked = False
        self._temporary_mode = False
        self._cooldown_until = 0.0
        self._last_lock_error = ""
        self._lock_listeners = []

        self._open_disk_connection()

    @staticmethod
    def _create_tables(conn):
        conn.execute(
            "CREATE TABLE IF NOT EXISTS profiles ("
            " user_id TEXT PRIMARY KEY, data TEXT NOT NULL, fetched_at REAL NOT NULL)"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS llm_results ("
            " cache_key TEXT PRIMARY KEY, result TEXT NOT NULL, created_at REAL NOT NULL)"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS mutual_counts ("
            " me TEXT NOT NULL, user_id TEXT NOT NULL, count INTEGER NOT NULL,"
            " fetched_at REAL NOT NULL, PRIMARY KEY (me, user_id))"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS mutual_friends ("
            " me TEXT NOT NULL, user_id TEXT NOT NULL, friends TEXT NOT NULL,"
            " fetched_at REAL NOT NULL, PRIMARY KEY (me, user_id))"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS encounters ("
            " user_id TEXT PRIMARY KEY,"
            " public_count INTEGER NOT NULL DEFAULT 0,"
            " private_count INTEGER NOT NULL DEFAULT 0,"
            " last_seen_at REAL NOT NULL DEFAULT 0)"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS encounter_visits ("
            " user_id TEXT NOT NULL, visit_key TEXT NOT NULL,"
            " is_public INTEGER NOT NULL, seen_at REAL NOT NULL,"
            " PRIMARY KEY (user_id, visit_key))"
        )
        conn.commit()

    def _open_disk_connection(self):
        with self._lock:
            if self._conn is None:
                self._conn = sqlite3.connect(
                    self.path,
                    timeout=self._timeout,
                    check_same_thread=False,
                )
            try:
                if self.path != ":memory:":
                    self._conn.execute("PRAGMA journal_mode=WAL")
                    self._conn.execute("PRAGMA synchronous=NORMAL")
                self._create_tables(self._conn)
                if self.path != ":memory:":
                    # 主动探测写锁：WAL 模式下已有表的 CREATE TABLE IF NOT EXISTS 不一定触发写锁检测
                    self._conn.execute("BEGIN IMMEDIATE")
                    self._conn.execute("ROLLBACK")
                self._schema_ready = True
                self._locked = False
                self._last_lock_error = ""
                self._cooldown_until = 0.0
            except sqlite3.OperationalError as exc:
                if not is_sqlite_lock_error(exc):
                    raise
                self._safe_rollback(self._conn)
                self._schema_ready = False
                self._locked = True
                self._last_lock_error = str(exc)
                self._cooldown_until = time.monotonic() + self._lock_cooldown
                self._ensure_mem_conn_locked()

    def _ensure_mem_conn_locked(self):
        if self._mem_conn is None:
            self._mem_conn = sqlite3.connect(":memory:", check_same_thread=False)
            self._create_tables(self._mem_conn)
        return self._mem_conn

    @staticmethod
    def _safe_rollback(conn):
        if conn is None:
            return
        try:
            conn.rollback()
        except Exception:
            pass

    # ---- 锁状态监听与恢复控制 ----

    @property
    def is_locked(self):
        with self._lock:
            return self._locked

    @property
    def is_temporary_mode(self):
        with self._lock:
            return self._temporary_mode

    def get_lock_status(self):
        with self._lock:
            return {
                "locked": self._locked,
                "temporary_mode": self._temporary_mode,
                "path": self.path,
                "error": self._last_lock_error,
            }

    def add_lock_listener(self, callback):
        with self._lock:
            if callback not in self._lock_listeners:
                self._lock_listeners.append(callback)

    def remove_lock_listener(self, callback):
        with self._lock:
            if callback in self._lock_listeners:
                self._lock_listeners.remove(callback)

    def _notify_lock_listeners(self, event):
        with self._lock:
            listeners = list(self._lock_listeners)
        for cb in listeners:
            try:
                cb(dict(event))
            except Exception:
                pass

    def set_temporary_mode(self, enabled):
        """切换临时内存模式（用户选择「暂不写入缓存，继续运行」时调用）。"""
        enabled = bool(enabled)
        with self._lock:
            self._temporary_mode = enabled
            if enabled:
                self._ensure_mem_conn_locked()
            event = {
                "locked": self._locked,
                "temporary_mode": self._temporary_mode,
                "path": self.path,
                "error": self._last_lock_error,
                "operation": "temporary_mode",
            }
        self._notify_lock_listeners(event)

    def retry_connection(self):
        """主动检测磁盘数据库是否已解除锁定；若已解锁则切回正常磁盘模式。

        返回 (ok: bool, error_message: str)。
        """
        event = None
        with self._lock:
            if self._conn is None:
                try:
                    self._conn = sqlite3.connect(
                        self.path,
                        timeout=self._timeout,
                        check_same_thread=False,
                    )
                except sqlite3.OperationalError as exc:
                    if is_sqlite_lock_error(exc):
                        self._locked = True
                        self._last_lock_error = str(exc)
                        self._cooldown_until = time.monotonic() + self._lock_cooldown
                        return False, str(exc)
                    raise
            try:
                if not self._schema_ready:
                    if self.path != ":memory:":
                        self._conn.execute("PRAGMA journal_mode=WAL")
                        self._conn.execute("PRAGMA synchronous=NORMAL")
                    self._create_tables(self._conn)
                    self._schema_ready = True
                # 真实探测写锁（纯 SELECT 在外部持有 RESERVED 锁时仍会成功，必须用 BEGIN IMMEDIATE）
                self._conn.execute("BEGIN IMMEDIATE")
                self._conn.execute("ROLLBACK")
                self._locked = False
                self._temporary_mode = False
                self._cooldown_until = 0.0
                self._last_lock_error = ""
                event = {
                    "locked": False,
                    "temporary_mode": False,
                    "path": self.path,
                    "error": "",
                    "operation": "retry",
                }
            except sqlite3.OperationalError as exc:
                self._safe_rollback(self._conn)
                if is_sqlite_lock_error(exc):
                    self._locked = True
                    self._last_lock_error = str(exc)
                    self._cooldown_until = time.monotonic() + self._lock_cooldown
                    return False, str(exc)
                return False, str(exc)
        if event is not None:
            self._notify_lock_listeners(event)
        return True, ""

    def close(self):
        with self._lock:
            for attr in ("_conn", "_mem_conn"):
                conn = getattr(self, attr, None)
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass
                    setattr(self, attr, None)

    def _use_memory_conn_locked(self):
        return self._temporary_mode or (not self._schema_ready)

    def _in_lock_cooldown_locked(self):
        return self._cooldown_until > 0.0 and time.monotonic() < self._cooldown_until

    def _record_lock_locked(self, exc, operation):
        self._safe_rollback(self._conn)
        self._locked = True
        self._last_lock_error = str(exc)
        self._cooldown_until = time.monotonic() + self._lock_cooldown
        return {
            "locked": True,
            "temporary_mode": self._temporary_mode,
            "path": self.path,
            "error": self._last_lock_error,
            "operation": operation,
        }

    def _record_recovered_locked(self, operation):
        if not self._locked:
            return None
        self._locked = False
        self._last_lock_error = ""
        self._cooldown_until = 0.0
        return {
            "locked": False,
            "temporary_mode": self._temporary_mode,
            "path": self.path,
            "error": "",
            "operation": operation,
        }

    # ---- 玩家简介缓存（按时间过期，过期判断由调用方按 fetched_at 做） ----

    def get_profile(self, user_id):
        """返回 (资料, 资料的获取时间)。读取不刷新时间：简介按获取时间绝对过期。"""
        lock_event = None
        row = None
        with self._lock:
            if self._use_memory_conn_locked():
                conn = self._ensure_mem_conn_locked()
                row = conn.execute(
                    "SELECT data, fetched_at FROM profiles WHERE user_id = ?", (user_id,)
                ).fetchone()
            elif self._in_lock_cooldown_locked():
                return None, 0.0
            else:
                try:
                    row = self._conn.execute(
                        "SELECT data, fetched_at FROM profiles WHERE user_id = ?", (user_id,)
                    ).fetchone()
                except sqlite3.OperationalError as exc:
                    if not is_sqlite_lock_error(exc):
                        raise
                    lock_event = self._record_lock_locked(exc, "get_profile")
        if lock_event is not None:
            self._notify_lock_listeners(lock_event)
            return None, 0.0
        if not row:
            return None, 0.0
        try:
            return json.loads(row[0]), row[1]
        except ValueError:
            return None, 0.0

    def put_profile(self, user_id, profile, max_age_seconds=None):
        """写入或更新资料；保留已过期的其他记录不自动清除，待下次使用时按需更新。"""
        del max_age_seconds  # 兼容旧调用签名：不再自动删除过期记录
        data = json.dumps(profile, ensure_ascii=False)
        event = None
        with self._lock:
            if self._use_memory_conn_locked():
                conn = self._ensure_mem_conn_locked()
                conn.execute(
                    "INSERT INTO profiles (user_id, data, fetched_at) VALUES (?, ?, ?) "
                    "ON CONFLICT(user_id) DO UPDATE SET data = excluded.data, fetched_at = excluded.fetched_at",
                    (user_id, data, time.time()),
                )
                conn.commit()
                return True
            if self._in_lock_cooldown_locked():
                return False
            try:
                self._conn.execute(
                    "INSERT INTO profiles (user_id, data, fetched_at) VALUES (?, ?, ?) "
                    "ON CONFLICT(user_id) DO UPDATE SET data = excluded.data, fetched_at = excluded.fetched_at",
                    (user_id, data, time.time()),
                )
                self._conn.commit()
                event = self._record_recovered_locked("put_profile")
            except sqlite3.OperationalError as exc:
                if not is_sqlite_lock_error(exc):
                    raise
                event = self._record_lock_locked(exc, "put_profile")
        if event is not None:
            self._notify_lock_listeners(event)
            return not event["locked"]
        return True

    # ---- LLM 结果缓存（按数量上限 + LRU 淘汰） ----

    def get_llm(self, cache_key):
        """命中时刷新使用时间（作为 LRU 淘汰的依据）。"""
        event = None
        row = None
        with self._lock:
            if self._use_memory_conn_locked():
                conn = self._ensure_mem_conn_locked()
                row = conn.execute(
                    "SELECT result FROM llm_results WHERE cache_key = ?", (cache_key,)
                ).fetchone()
                if row:
                    conn.execute(
                        "UPDATE llm_results SET created_at = ? WHERE cache_key = ?",
                        (time.time(), cache_key),
                    )
                    conn.commit()
            elif self._in_lock_cooldown_locked():
                return None
            else:
                try:
                    row = self._conn.execute(
                        "SELECT result FROM llm_results WHERE cache_key = ?", (cache_key,)
                    ).fetchone()
                    if row:
                        self._conn.execute(
                            "UPDATE llm_results SET created_at = ? WHERE cache_key = ?",
                            (time.time(), cache_key),
                        )
                        self._conn.commit()
                        event = self._record_recovered_locked("get_llm")
                except sqlite3.OperationalError as exc:
                    if not is_sqlite_lock_error(exc):
                        raise
                    event = self._record_lock_locked(exc, "get_llm")
        if event is not None:
            self._notify_lock_listeners(event)
        if not row:
            return None
        try:
            return json.loads(row[0])
        except ValueError:
            return None

    def put_llm(self, cache_key, result, max_count=None):
        """写入 LLM 结果；给 max_count 时淘汰最久未用的条目。"""
        data = json.dumps(result, ensure_ascii=False)
        event = None
        with self._lock:
            if self._use_memory_conn_locked():
                conn = self._ensure_mem_conn_locked()
                self._put_llm_on(conn, cache_key, data, max_count)
                return True
            if self._in_lock_cooldown_locked():
                return False
            try:
                self._put_llm_on(self._conn, cache_key, data, max_count)
                event = self._record_recovered_locked("put_llm")
            except sqlite3.OperationalError as exc:
                if not is_sqlite_lock_error(exc):
                    raise
                event = self._record_lock_locked(exc, "put_llm")
        if event is not None:
            self._notify_lock_listeners(event)
            return not event["locked"]
        return True

    @staticmethod
    def _put_llm_on(conn, cache_key, data, max_count):
        conn.execute(
            "INSERT INTO llm_results (cache_key, result, created_at) VALUES (?, ?, ?) "
            "ON CONFLICT(cache_key) DO UPDATE SET result = excluded.result, created_at = excluded.created_at",
            (cache_key, data, time.time()),
        )
        if max_count is not None and max_count > 0:
            (count,) = conn.execute("SELECT COUNT(*) FROM llm_results").fetchone()
            extra = count - max_count
            if extra > 0:
                conn.execute(
                    "DELETE FROM llm_results WHERE cache_key IN "
                    "(SELECT cache_key FROM llm_results ORDER BY created_at ASC LIMIT ?)",
                    (extra,),
                )
        conn.commit()

    def clear_llm(self):
        event = None
        with self._lock:
            if self._use_memory_conn_locked():
                conn = self._ensure_mem_conn_locked()
                conn.execute("DELETE FROM llm_results")
                conn.commit()
                return True
            try:
                self._conn.execute("DELETE FROM llm_results")
                self._conn.commit()
                event = self._record_recovered_locked("clear_llm")
            except sqlite3.OperationalError as exc:
                if not is_sqlite_lock_error(exc):
                    raise
                event = self._record_lock_locked(exc, "clear_llm")
        if event is not None:
            self._notify_lock_listeners(event)
            return not event["locked"]
        return True

    # ---- 共同好友数缓存（按获取时间绝对过期，过期判断由调用方做） ----

    def get_mutual_count(self, me, user_id):
        """返回 (共同好友数, 获取时间)；无记录时 (None, 0.0)。读取不刷新时间。"""
        lock_event = None
        row = None
        with self._lock:
            if self._use_memory_conn_locked():
                conn = self._ensure_mem_conn_locked()
                row = conn.execute(
                    "SELECT count, fetched_at FROM mutual_counts WHERE me = ? AND user_id = ?",
                    (me, user_id),
                ).fetchone()
            elif self._in_lock_cooldown_locked():
                return None, 0.0
            else:
                try:
                    row = self._conn.execute(
                        "SELECT count, fetched_at FROM mutual_counts WHERE me = ? AND user_id = ?",
                        (me, user_id),
                    ).fetchone()
                except sqlite3.OperationalError as exc:
                    if not is_sqlite_lock_error(exc):
                        raise
                    lock_event = self._record_lock_locked(exc, "get_mutual_count")
        if lock_event is not None:
            self._notify_lock_listeners(lock_event)
            return None, 0.0
        if not row:
            return None, 0.0
        return int(row[0]), row[1]

    def put_mutual_count(self, me, user_id, count):
        event = None
        with self._lock:
            if self._use_memory_conn_locked():
                conn = self._ensure_mem_conn_locked()
                conn.execute(
                    "INSERT INTO mutual_counts (me, user_id, count, fetched_at) VALUES (?, ?, ?, ?) "
                    "ON CONFLICT(me, user_id) DO UPDATE SET"
                    " count = excluded.count, fetched_at = excluded.fetched_at",
                    (me, user_id, int(count), time.time()),
                )
                conn.commit()
                return True
            if self._in_lock_cooldown_locked():
                return False
            try:
                self._conn.execute(
                    "INSERT INTO mutual_counts (me, user_id, count, fetched_at) VALUES (?, ?, ?, ?) "
                    "ON CONFLICT(me, user_id) DO UPDATE SET"
                    " count = excluded.count, fetched_at = excluded.fetched_at",
                    (me, user_id, int(count), time.time()),
                )
                self._conn.commit()
                event = self._record_recovered_locked("put_mutual_count")
            except sqlite3.OperationalError as exc:
                if not is_sqlite_lock_error(exc):
                    raise
                event = self._record_lock_locked(exc, "put_mutual_count")
        if event is not None:
            self._notify_lock_listeners(event)
            return not event["locked"]
        return True

    def get_mutual_friends(self, me, user_id):
        """返回 (共同好友列表, 获取时间)；无记录时 (None, 0.0)。读取不刷新时间。"""
        lock_event = None
        row = None
        with self._lock:
            if self._use_memory_conn_locked():
                conn = self._ensure_mem_conn_locked()
                row = conn.execute(
                    "SELECT friends, fetched_at FROM mutual_friends WHERE me = ? AND user_id = ?",
                    (me, user_id),
                ).fetchone()
            elif self._in_lock_cooldown_locked():
                return None, 0.0
            else:
                try:
                    row = self._conn.execute(
                        "SELECT friends, fetched_at FROM mutual_friends WHERE me = ? AND user_id = ?",
                        (me, user_id),
                    ).fetchone()
                except sqlite3.OperationalError as exc:
                    if not is_sqlite_lock_error(exc):
                        raise
                    lock_event = self._record_lock_locked(exc, "get_mutual_friends")
        if lock_event is not None:
            self._notify_lock_listeners(lock_event)
            return None, 0.0
        if not row:
            return None, 0.0
        try:
            return json.loads(row[0]), row[1]
        except (ValueError, TypeError):
            return None, 0.0

    def put_mutual_friends(self, me, user_id, friends):
        event = None
        with self._lock:
            if self._use_memory_conn_locked():
                conn = self._ensure_mem_conn_locked()
                conn.execute(
                    "INSERT INTO mutual_friends (me, user_id, friends, fetched_at) VALUES (?, ?, ?, ?) "
                    "ON CONFLICT(me, user_id) DO UPDATE SET"
                    " friends = excluded.friends, fetched_at = excluded.fetched_at",
                    (me, user_id, json.dumps(friends, ensure_ascii=False), time.time()),
                )
                conn.commit()
                return True
            if self._in_lock_cooldown_locked():
                return False
            try:
                self._conn.execute(
                    "INSERT INTO mutual_friends (me, user_id, friends, fetched_at) VALUES (?, ?, ?, ?) "
                    "ON CONFLICT(me, user_id) DO UPDATE SET"
                    " friends = excluded.friends, fetched_at = excluded.fetched_at",
                    (me, user_id, json.dumps(friends, ensure_ascii=False), time.time()),
                )
                self._conn.commit()
                event = self._record_recovered_locked("put_mutual_friends")
            except sqlite3.OperationalError as exc:
                if not is_sqlite_lock_error(exc):
                    raise
                event = self._record_lock_locked(exc, "put_mutual_friends")
        if event is not None:
            self._notify_lock_listeners(event)
            return not event["locked"]
        return True

    def clear_profiles(self):
        """清空简介与共同好友缓存（保留相遇次数历史记录）。"""
        event = None
        with self._lock:
            if self._use_memory_conn_locked():
                conn = self._ensure_mem_conn_locked()
                conn.execute("DELETE FROM profiles")
                conn.execute("DELETE FROM mutual_counts")
                conn.execute("DELETE FROM mutual_friends")
                conn.commit()
                return True
            try:
                self._conn.execute("DELETE FROM profiles")
                self._conn.execute("DELETE FROM mutual_counts")
                self._conn.execute("DELETE FROM mutual_friends")
                self._conn.commit()
                event = self._record_recovered_locked("clear_profiles")
            except sqlite3.OperationalError as exc:
                if not is_sqlite_lock_error(exc):
                    raise
                event = self._record_lock_locked(exc, "clear_profiles")
        if event is not None:
            self._notify_lock_listeners(event)
            return not event["locked"]
        return True

    # ---- 相遇次数记录（按 (user_id, visit_key) 去重，区分公开房 / 私人房） ----

    def record_encounter(self, user_id, visit_key, is_public, seen_at=None):
        """在指定实例访问 visit_key 中记录碰到一次 user_id。

        同一 (user_id, visit_key) 只计一次，避免同房间断线重连或重启重放日志时重复累加。
        返回 (是否新增计数, {"total", "public", "private", "last_seen_at"})。
        """
        if not user_id or not visit_key:
            return False, self.get_encounter(user_id)
        ts = float(seen_at if seen_at is not None else time.time())
        pub_flag = 1 if is_public else 0
        pub_inc = 1 if is_public else 0
        priv_inc = 0 if is_public else 1
        inserted = False
        event = None
        with self._lock:
            if self._use_memory_conn_locked():
                conn = self._ensure_mem_conn_locked()
                inserted = self._record_encounter_on(conn, user_id, visit_key, pub_flag, pub_inc, priv_inc, ts)
                return inserted, self.get_encounter(user_id)
            if self._in_lock_cooldown_locked():
                return False, {"total": 0, "public": 0, "private": 0, "last_seen_at": 0.0}
            try:
                inserted = self._record_encounter_on(self._conn, user_id, visit_key, pub_flag, pub_inc, priv_inc, ts)
                event = self._record_recovered_locked("record_encounter")
            except sqlite3.OperationalError as exc:
                if not is_sqlite_lock_error(exc):
                    raise
                event = self._record_lock_locked(exc, "record_encounter")
        if event is not None:
            self._notify_lock_listeners(event)
            if event["locked"]:
                return False, {"total": 0, "public": 0, "private": 0, "last_seen_at": 0.0}
        return inserted, self.get_encounter(user_id)

    @staticmethod
    def _record_encounter_on(conn, user_id, visit_key, pub_flag, pub_inc, priv_inc, ts):
        cur = conn.execute(
            "INSERT OR IGNORE INTO encounter_visits (user_id, visit_key, is_public, seen_at) "
            "VALUES (?, ?, ?, ?)",
            (user_id, visit_key, pub_flag, ts),
        )
        inserted = cur.rowcount > 0
        if inserted:
            conn.execute(
                "INSERT INTO encounters (user_id, public_count, private_count, last_seen_at) "
                "VALUES (?, ?, ?, ?) "
                "ON CONFLICT(user_id) DO UPDATE SET "
                " public_count = encounters.public_count + excluded.public_count,"
                " private_count = encounters.private_count + excluded.private_count,"
                " last_seen_at = MAX(encounters.last_seen_at, excluded.last_seen_at)",
                (user_id, pub_inc, priv_inc, ts),
            )
            conn.commit()
        return inserted

    def get_encounter(self, user_id):
        """返回 {"total": 总次数, "public": 公开房次数, "private": 私人房次数, "last_seen_at": 最近时间}。"""
        empty = {"total": 0, "public": 0, "private": 0, "last_seen_at": 0.0}
        if not user_id:
            return empty
        lock_event = None
        row = None
        with self._lock:
            if self._use_memory_conn_locked():
                conn = self._ensure_mem_conn_locked()
                row = conn.execute(
                    "SELECT public_count, private_count, last_seen_at FROM encounters WHERE user_id = ?",
                    (user_id,),
                ).fetchone()
            elif self._in_lock_cooldown_locked():
                return empty
            else:
                try:
                    row = self._conn.execute(
                        "SELECT public_count, private_count, last_seen_at FROM encounters WHERE user_id = ?",
                        (user_id,),
                    ).fetchone()
                except sqlite3.OperationalError as exc:
                    if not is_sqlite_lock_error(exc):
                        raise
                    lock_event = self._record_lock_locked(exc, "get_encounter")
        if lock_event is not None:
            self._notify_lock_listeners(lock_event)
            return empty
        if not row:
            return empty
        pub, priv, last_seen = int(row[0]), int(row[1]), float(row[2])
        return {"total": pub + priv, "public": pub, "private": priv, "last_seen_at": last_seen}

    def get_encounters(self, user_ids):
        """批量查询多位玩家的相遇统计，返回 {user_id: {"total", "public", "private", "last_seen_at"}}。"""
        uids = [u for u in set(user_ids or ()) if u]
        if not uids:
            return {}
        out = {}
        lock_event = None
        with self._lock:
            if self._use_memory_conn_locked():
                conn = self._ensure_mem_conn_locked()
                self._fetch_encounters_on(conn, uids, out)
                return out
            if self._in_lock_cooldown_locked():
                return {}
            try:
                self._fetch_encounters_on(self._conn, uids, out)
            except sqlite3.OperationalError as exc:
                if not is_sqlite_lock_error(exc):
                    raise
                lock_event = self._record_lock_locked(exc, "get_encounters")
        if lock_event is not None:
            self._notify_lock_listeners(lock_event)
            return {}
        return out

    @staticmethod
    def _fetch_encounters_on(conn, uids, out):
        for i in range(0, len(uids), 500):
            batch = uids[i:i + 500]
            placeholders = ",".join("?" for _ in batch)
            rows = conn.execute(
                "SELECT user_id, public_count, private_count, last_seen_at "
                "FROM encounters WHERE user_id IN (%s)" % placeholders,
                batch,
            ).fetchall()
            for uid, pub, priv, last_seen in rows:
                pub_i, priv_i = int(pub), int(priv)
                out[uid] = {
                    "total": pub_i + priv_i,
                    "public": pub_i,
                    "private": priv_i,
                    "last_seen_at": float(last_seen),
                }
