"""PoC: 50 sesiones intentan tomar el mismo cupo a la vez; solo una debe ganar.
Luego: un hold vencido no debe bloquear a otro usuario; un link vencido no confirma."""
import asyncio, hashlib, secrets
import asyncpg

DSN = "postgresql://postgres@/postgres?host=/tmp&port=5499"
SLOT = "[2026-12-01 09:00-05, 2026-12-01 09:20-05)"


async def new_session(pool, minutes=15):
    token = secrets.token_urlsafe(32)
    h = hashlib.sha256(token.encode()).digest()
    sid = await pool.fetchval(
        "INSERT INTO booking_sessions(token_hash, expires_at) VALUES ($1, now() + make_interval(mins => $2)) RETURNING id",
        h, minutes)
    return token, sid


async def hold(pool, token, prof=1, period=SLOT, hold_minutes=5):
    h = hashlib.sha256(token.encode()).digest()
    async with pool.acquire() as c, c.transaction():
        s = await c.fetchrow(
            "SELECT id FROM booking_sessions WHERE token_hash=$1 AND status='ACTIVE' AND expires_at > now() FOR UPDATE", h)
        if not s:
            return "410"
        # 1) liberar holds vencidos que choquen con este cupo (expiración perezosa)
        await c.execute("""UPDATE reservations SET status='EXPIRED'
            WHERE status='HELD' AND hold_expires_at <= now()
              AND professional_id=$1 AND period && $2::text::tstzrange""", prof, period)
        # 2) soltar el hold anterior de esta misma sesión
        await c.execute("UPDATE reservations SET status='RELEASED' WHERE session_id=$1 AND status='HELD'", s["id"])
        # 3) intentar apartar: el EXCLUDE constraint decide quién gana
        try:
            async with c.transaction():
                await c.execute("""INSERT INTO reservations(session_id, professional_id, period, status, hold_expires_at)
                    SELECT $1, $2, $3::text::tstzrange, 'HELD',
                           LEAST(now() + make_interval(mins => $4), bs.expires_at)
                    FROM booking_sessions bs WHERE bs.id=$1""", s["id"], prof, period, hold_minutes)
            return "201"
        except asyncpg.exceptions.ExclusionViolationError:
            return "409"


async def confirm(pool, token):
    h = hashlib.sha256(token.encode()).digest()
    async with pool.acquire() as c, c.transaction():
        s = await c.fetchrow(
            "SELECT id FROM booking_sessions WHERE token_hash=$1 AND status='ACTIVE' AND expires_at > now() FOR UPDATE", h)
        if not s:
            return "410"
        r = await c.fetchrow("""UPDATE reservations SET status='CONFIRMED', hold_expires_at=NULL
            WHERE session_id=$1 AND status='HELD' AND hold_expires_at > now() RETURNING id""", s["id"])
        if not r:
            return "409"
        await c.execute("UPDATE booking_sessions SET status='USED' WHERE id=$1", s["id"])
        return "200"


async def main():
    pool = await asyncpg.create_pool(DSN, min_size=10, max_size=50)
    await pool.execute("TRUNCATE reservations, booking_sessions")

    # Test 1: carrera de 50 usuarios por el mismo cupo
    tokens = [ (await new_session(pool))[0] for _ in range(50) ]
    res = await asyncio.gather(*(hold(pool, t) for t in tokens))
    print("T1 carrera:", {k: res.count(k) for k in set(res)})
    assert res.count("201") == 1

    # Test 2: el ganador confirma; un token usado ya no sirve
    winner = tokens[res.index("201")]
    print("T2 confirmar:", await confirm(pool, winner), "| reusar link:", await confirm(pool, winner))

    # Test 3: hold vencido no bloquea
    await pool.execute("TRUNCATE reservations, booking_sessions")
    a, _ = await new_session(pool); b, _ = await new_session(pool)
    print("T3 A aparta:", await hold(pool, a))
    await pool.execute("UPDATE reservations SET hold_expires_at = now() - interval '1 second'")
    print("T3 B tras vencer hold de A:", await hold(pool, b), "| A intenta confirmar:", await confirm(pool, a))

    # Test 4: link vencido -> 410
    c_tok, _ = await new_session(pool)
    await pool.execute("UPDATE booking_sessions SET expires_at = now() - interval '1 second' WHERE status='ACTIVE' AND id NOT IN (SELECT session_id FROM reservations)")
    print("T4 link vencido:", await hold(pool, c_tok, period="[2026-12-01 10:00-05, 2026-12-01 10:20-05)"))

    # Test 5: cupos solapados (no idénticos) también chocan
    await pool.execute("TRUNCATE reservations, booking_sessions")
    x, _ = await new_session(pool); y, _ = await new_session(pool)
    print("T5 X 9:00-9:20:", await hold(pool, x), "| Y 9:10-9:30:",
          await hold(pool, y, period="[2026-12-01 09:10-05, 2026-12-01 09:30-05)"))
    await pool.close()

asyncio.run(main())
