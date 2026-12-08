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


class CacheStore:
    def __init__(self, path):
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS profiles ("
            " user_id TEXT PRIMARY KEY, data TEXT NOT NULL, fetched_at REAL NOT NULL)"
        )
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS llm_results ("
            " cache_key TEXT PRIMARY KEY, result TEXT NOT NULL, created_at REAL NOT NULL)"
        )
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS mutual_counts ("
            " me TEXT NOT NULL, user_id TEXT NOT NULL, count INTEGER NOT NULL,"
            " fetched_at REAL NOT NULL, PRIMARY KEY (me, user_id))"
        )
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS mutual_friends ("
            " me TEXT NOT NULL, user_id TEXT NOT NULL, friends TEXT NOT NULL,"
            " fetched_at REAL NOT NULL, PRIMARY KEY (me, user_id))"
        )
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS encounters ("
            " user_id TEXT PRIMARY KEY,"
            " public_count INTEGER NOT NULL DEFAULT 0,"
            " private_count INTEGER NOT NULL DEFAULT 0,"
            " last_seen_at REAL NOT NULL DEFAULT 0)"
        )
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS encounter_visits ("
            " user_id TEXT NOT NULL, visit_key TEXT NOT NULL,"
            " is_public INTEGER NOT NULL, seen_at REAL NOT NULL,"
            " PRIMARY KEY (user_id, visit_key))"
        )
        self._conn.commit()

    # ---- 玩家简介缓存（按时间过期，过期判断由调用方按 fetched_at 做） ----

    def get_profile(self, user_id):
        """返回 (资料, 资料的获取时间)。读取不刷新时间：简介按获取时间绝对过期。"""
        with self._lock:
            row = self._conn.execute(
                "SELECT data, fetched_at FROM profiles WHERE user_id = ?", (user_id,)
            ).fetchone()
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
        with self._lock:
            self._conn.execute(
                "INSERT INTO profiles (user_id, data, fetched_at) VALUES (?, ?, ?) "
                "ON CONFLICT(user_id) DO UPDATE SET data = excluded.data, fetched_at = excluded.fetched_at",
                (user_id, data, time.time()),
            )
            self._conn.commit()

    # ---- LLM 结果缓存（按数量上限 + LRU 淘汰） ----

    def get_llm(self, cache_key):
        """命中时刷新使用时间（作为 LRU 淘汰的依据）。"""
        with self._lock:
            row = self._conn.execute(
                "SELECT result FROM llm_results WHERE cache_key = ?", (cache_key,)
            ).fetchone()
            if row:
                self._conn.execute(
                    "UPDATE llm_results SET created_at = ? WHERE cache_key = ?",
                    (time.time(), cache_key),
                )
                self._conn.commit()
        if not row:
            return None
        try:
            return json.loads(row[0])
        except ValueError:
            return None

    def put_llm(self, cache_key, result, max_count=None):
        """写入 LLM 结果；给 max_count 时淘汰最久未用的条目。"""
        data = json.dumps(result, ensure_ascii=False)
        with self._lock:
            self._conn.execute(
                "INSERT INTO llm_results (cache_key, result, created_at) VALUES (?, ?, ?) "
                "ON CONFLICT(cache_key) DO UPDATE SET result = excluded.result, created_at = excluded.created_at",
                (cache_key, data, time.time()),
            )
            if max_count is not None and max_count > 0:
                (count,) = self._conn.execute("SELECT COUNT(*) FROM llm_results").fetchone()
                extra = count - max_count
                if extra > 0:
                    self._conn.execute(
                        "DELETE FROM llm_results WHERE cache_key IN "
                        "(SELECT cache_key FROM llm_results ORDER BY created_at ASC LIMIT ?)",
                        (extra,),
                    )
            self._conn.commit()

    def clear_llm(self):
        with self._lock:
            self._conn.execute("DELETE FROM llm_results")
            self._conn.commit()

    # ---- 共同好友数缓存（按获取时间绝对过期，过期判断由调用方做） ----

    def get_mutual_count(self, me, user_id):
        """返回 (共同好友数, 获取时间)；无记录时 (None, 0.0)。读取不刷新时间。"""
        with self._lock:
            row = self._conn.execute(
                "SELECT count, fetched_at FROM mutual_counts WHERE me = ? AND user_id = ?",
                (me, user_id),
            ).fetchone()
        if not row:
            return None, 0.0
        return int(row[0]), row[1]

    def put_mutual_count(self, me, user_id, count):
        with self._lock:
            self._conn.execute(
                "INSERT INTO mutual_counts (me, user_id, count, fetched_at) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(me, user_id) DO UPDATE SET"
                " count = excluded.count, fetched_at = excluded.fetched_at",
                (me, user_id, int(count), time.time()),
            )
            self._conn.commit()

    def get_mutual_friends(self, me, user_id):
        """返回 (共同好友列表, 获取时间)；无记录时 (None, 0.0)。读取不刷新时间。"""
        with self._lock:
            row = self._conn.execute(
                "SELECT friends, fetched_at FROM mutual_friends WHERE me = ? AND user_id = ?",
                (me, user_id),
            ).fetchone()
        if not row:
            return None, 0.0
        try:
            return json.loads(row[0]), row[1]
        except (ValueError, TypeError):
            return None, 0.0

    def put_mutual_friends(self, me, user_id, friends):
        with self._lock:
            self._conn.execute(
                "INSERT INTO mutual_friends (me, user_id, friends, fetched_at) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(me, user_id) DO UPDATE SET"
                " friends = excluded.friends, fetched_at = excluded.fetched_at",
                (me, user_id, json.dumps(friends, ensure_ascii=False), time.time()),
            )
            self._conn.commit()

    def clear_profiles(self):
        """清空简介与共同好友缓存（保留相遇次数历史记录）。"""
        with self._lock:
            self._conn.execute("DELETE FROM profiles")
            self._conn.execute("DELETE FROM mutual_counts")
            self._conn.execute("DELETE FROM mutual_friends")
            self._conn.commit()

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
        with self._lock:
            cur = self._conn.execute(
                "INSERT OR IGNORE INTO encounter_visits (user_id, visit_key, is_public, seen_at) "
                "VALUES (?, ?, ?, ?)",
                (user_id, visit_key, pub_flag, ts),
            )
            inserted = cur.rowcount > 0
            if inserted:
                self._conn.execute(
                    "INSERT INTO encounters (user_id, public_count, private_count, last_seen_at) "
                    "VALUES (?, ?, ?, ?) "
                    "ON CONFLICT(user_id) DO UPDATE SET "
                    " public_count = encounters.public_count + excluded.public_count,"
                    " private_count = encounters.private_count + excluded.private_count,"
                    " last_seen_at = MAX(encounters.last_seen_at, excluded.last_seen_at)",
                    (user_id, pub_inc, priv_inc, ts),
                )
                self._conn.commit()
        return inserted, self.get_encounter(user_id)

    def get_encounter(self, user_id):
        """返回 {"total": 总次数, "public": 公开房次数, "private": 私人房次数, "last_seen_at": 最近时间}。"""
        if not user_id:
            return {"total": 0, "public": 0, "private": 0, "last_seen_at": 0.0}
        with self._lock:
            row = self._conn.execute(
                "SELECT public_count, private_count, last_seen_at FROM encounters WHERE user_id = ?",
                (user_id,),
            ).fetchone()
        if not row:
            return {"total": 0, "public": 0, "private": 0, "last_seen_at": 0.0}
        pub, priv, last_seen = int(row[0]), int(row[1]), float(row[2])
        return {"total": pub + priv, "public": pub, "private": priv, "last_seen_at": last_seen}

    def get_encounters(self, user_ids):
        """批量查询多位玩家的相遇统计，返回 {user_id: {"total", "public", "private", "last_seen_at"}}。"""
        uids = [u for u in set(user_ids or ()) if u]
        if not uids:
            return {}
        out = {}
        with self._lock:
            for i in range(0, len(uids), 500):
                batch = uids[i:i + 500]
                placeholders = ",".join("?" for _ in batch)
                rows = self._conn.execute(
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
        return out
