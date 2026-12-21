// AnyImageSet Web — Cloudflare Worker. Hợp đồng: ../API.md
// Lưu tệp: R2 (binding BUCKET) nếu có, không thì KV (binding FILES, tự hết hạn bằng TTL). Dữ liệu đơn: D1 (binding DB).

const TTL_S = 3 * 24 * 3600;
const TTL_MS = TTL_S * 1000;
const SESSION_S = 30 * 24 * 3600;
const MAX_LINES = 30;
const MAX_UPLOAD = 20 * 1024 * 1024;
const MAX_OUT = 25 * 1024 * 1024;        // giới hạn 1 giá trị KV
const AGENT_ONLINE_MS = 60_000;
const MODES = ["draft", "scene", "asset", "magenta", "gif", "split"];
const LEGACY = { image: "scene", transparent: "asset" };
const API_TOKEN_S = 180 * 24 * 3600;
const RATIOS = ["", "1:1", "16:9", "9:16", "4:3", "3:4", "21:9", "9:21"];
const TYPES = { png: "image/png", gif: "image/gif", webp: "image/webp", jpg: "image/jpeg", jpeg: "image/jpeg", zip: "application/zip", txt: "text/plain; charset=utf-8" };

const enc = new TextEncoder();

function json(data, status = 200, headers = {}) {
  return new Response(JSON.stringify(data), { status, headers: { "content-type": "application/json; charset=utf-8", "cache-control": "no-store", ...headers } });
}
const fail = (error, status = 400) => json({ ok: false, error }, status);

function b64url(buf) {
  let s = "";
  for (const b of new Uint8Array(buf)) s += String.fromCharCode(b);
  return btoa(s).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}
function b64urlText(text) { return b64url(enc.encode(text)); }
function unb64urlText(s) {
  const bin = atob(s.replace(/-/g, "+").replace(/_/g, "/"));
  return new TextDecoder().decode(Uint8Array.from(bin, c => c.charCodeAt(0)));
}

async function hmac(secret, data) {
  const key = await crypto.subtle.importKey("raw", enc.encode(secret), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  return b64url(await crypto.subtle.sign("HMAC", key, enc.encode(data)));
}

// So sánh hằng thời gian (băm trước để độ dài bằng nhau).
async function same(a, b) {
  const [x, y] = await Promise.all([a, b].map(v => crypto.subtle.digest("SHA-256", enc.encode(String(v)))));
  const u = new Uint8Array(x), v = new Uint8Array(y);
  let d = 0;
  for (let i = 0; i < u.length; i++) d |= u[i] ^ v[i];
  return d === 0;
}

function codes(env) {
  return String(env.INVITE_CODES || "").split(/[\n,]/).map(s => s.trim()).filter(Boolean);
}

async function session(req, env) {
  const bearer = /^Bearer\s+(\S+)$/i.exec(req.headers.get("authorization") || "");
  const m = bearer ? [null, bearer[1]] : /(?:^|;\s*)sid=([^;]+)/.exec(req.headers.get("cookie") || "");
  if (!m) return null;
  const [body, sig] = m[1].split(".");
  if (!body || !sig || !(await same(sig, await hmac(env.SESSION_SECRET, body)))) return null;
  try {
    const s = JSON.parse(unb64urlText(body));
    return s.exp > Date.now() ? s : null;
  } catch { return null; }
}

async function makeToken(env, name, admin, seconds) {
  const body = b64urlText(JSON.stringify({ n: name, a: !!admin, exp: Date.now() + seconds * 1000 }));
  return `${body}.${await hmac(env.SESSION_SECRET, body)}`;
}
async function sessionCookie(env, name, admin) {
  return `sid=${await makeToken(env, name, admin, SESSION_S)}; Path=/; HttpOnly; Secure; SameSite=Lax; Max-Age=${SESSION_S}`;
}

const owns = (s, job) => s.a || job.owner.toLowerCase() === s.n.toLowerCase();

function cleanName(name, fallback = "file") {
  const s = String(name || "").normalize("NFC").replace(/[\\/:*?"<>|\x00-\x1f]/g, "_").replace(/^\.+/, "").trim().slice(0, 120);
  return s || fallback;
}
const ext = name => (/\.([a-z0-9]+)$/i.exec(name) || [, ""])[1].toLowerCase();
const newId = () => b64url(crypto.getRandomValues(new Uint8Array(9))).replace(/[-_]/g, "x");

// ---------------------------------------------------------------- lưu tệp
const store = {
  async put(env, key, data, type) {
    if (env.BUCKET) return env.BUCKET.put(key, data, { httpMetadata: { contentType: type } });
    return env.FILES.put(key, data, { expirationTtl: TTL_S, metadata: { type } });
  },
  async get(env, key) {
    if (env.BUCKET) {
      const o = await env.BUCKET.get(key);
      return o && { body: o.body, size: o.size };
    }
    const r = await env.FILES.getWithMetadata(key, { type: "stream" });
    return r.value && { body: r.value };
  },
  async delPrefix(env, prefix) {
    if (env.BUCKET) {
      let cursor;
      do {
        const l = await env.BUCKET.list({ prefix, cursor });
        if (l.objects.length) await env.BUCKET.delete(l.objects.map(o => o.key));
        cursor = l.truncated ? l.cursor : undefined;
      } while (cursor);
      return;
    }
    let cursor;
    do {
      const l = await env.FILES.list({ prefix, cursor });
      await Promise.all(l.keys.map(k => env.FILES.delete(k.name)));
      cursor = l.list_complete ? undefined : l.cursor;
    } while (cursor);
  },
};

const maxBytes = env => Number(env.MAX_BYTES || (env.BUCKET ? 9e9 : 950e6));
async function usedBytes(env) {
  const r = await env.DB.prepare("SELECT COALESCE(SUM(bytes),0) AS b FROM jobs WHERE created > ?").bind(Date.now() - TTL_MS).first();
  return r.b;
}

function view(row) {
  return {
    id: row.id, owner: row.owner, created: row.created, updated: row.updated, expires: row.created + TTL_MS,
    mode: row.mode, params: JSON.parse(row.params || "{}"), status: row.status, message: row.message || "",
    progress: { done: row.done || 0, total: row.total || 0 }, files: JSON.parse(row.files || "[]"), zip: zipsOf(row)[0] || null, zips: zipsOf(row),
    title: JSON.parse(row.params || "{}").title || "",
  };
}
function zipsOf(row) {
  if (!row.zip) return [];
  if (row.zip[0] === "[") { try { return JSON.parse(row.zip); } catch { return []; } }
  return [row.zip];
}

// ---------------------------------------------------------------- người dùng
async function login(req, env) {
  const ip = req.headers.get("cf-connecting-ip") || "?";
  const now = Date.now();
  const f = await env.DB.prepare("SELECT n, ts FROM fails WHERE ip = ?").bind(ip).first();
  if (f && f.n >= 8 && now - f.ts < 15 * 60_000) return fail("Nhập sai quá nhiều lần, thử lại sau 15 phút.", 429);
  let body;
  try { body = await req.json(); } catch { return fail("Dữ liệu không hợp lệ."); }
  const code = String(body.code || "").trim();
  const name = String(body.name || "").normalize("NFC").replace(/[\x00-\x1f<>]/g, "").trim().slice(0, 40);
  if (!name) return fail("Nhập tên của bạn.");
  let admin = !!env.ADMIN_CODE && (await same(code, env.ADMIN_CODE));
  let okCode = admin;
  for (const c of codes(env)) if (await same(code, c)) okCode = true;
  if (!okCode) {
    await env.DB.prepare("INSERT INTO fails (ip, n, ts) VALUES (?, 1, ?) ON CONFLICT(ip) DO UPDATE SET n = CASE WHEN ? - ts > 900000 THEN 1 ELSE n + 1 END, ts = ?")
      .bind(ip, now, now, now).run();
    return fail("Mã mời không đúng.", 403);
  }
  await env.DB.prepare("DELETE FROM fails WHERE ip = ?").bind(ip).run();
  return json({ ok: true, name, admin, token: await makeToken(env, name, admin, API_TOKEN_S) }, 200, { "set-cookie": await sessionCookie(env, name, admin) });
}

function parseLines(text) {
  return String(text || "").replace(/^\uFEFF/, "").split(/\r?\n/).map(s => s.trim()).filter(Boolean);
}

async function createJob(req, env, s) {
  let form;
  try { form = await req.formData(); } catch { return fail("Dữ liệu gửi lên không hợp lệ."); }
  const mode0 = String(form.get("mode") || "");
  const mode = LEGACY[mode0] || mode0;
  if (!MODES.includes(mode)) return fail("Chế độ không hợp lệ.");
  const ratio = String(form.get("ratio") || "");
  if (!RATIOS.includes(ratio)) return fail("Tỉ lệ không hợp lệ.");
  const prompts = parseLines(form.get("prompts")).map(l => l.slice(0, 2000));
  const assets = parseLines(form.get("assets")).map(l => l.slice(0, 300));
  const image = form.get("image");
  const hasImage = image && typeof image === "object" && image.size > 0;
  if (hasImage && image.size > MAX_UPLOAD) return fail("Ảnh quá 20 MB.");
  if (hasImage && !/^image\/(png|jpeg|webp|gif)$/.test(image.type)) return fail("Chỉ nhận ảnh PNG, JPG, WEBP, GIF.");
  if (mode === "split") {
    if (!hasImage) return fail("Chọn ảnh tổng cần tách.");
    if (!assets.length || assets.length > MAX_LINES) return fail(`Danh sách sprite cần từ 1 đến ${MAX_LINES} dòng.`);
  } else if (!prompts.length || prompts.length > MAX_LINES) {
    return fail(`Cần từ 1 đến ${MAX_LINES} dòng mô tả.`);
  }
  const used = await usedBytes(env);
  if (used + (hasImage ? image.size : 0) > maxBytes(env) * 0.9) return fail("Kho ảnh đang đầy, chờ ảnh cũ tự xoá (tối đa 3 ngày) rồi đặt lại.", 507);

  const id = newId();
  const params = {
    prompts, ratio, style: String(form.get("style") || "").slice(0, 3000), title: String(form.get("title") || "").replace(/[\x00-\x1f<>]/g, "").trim().slice(0, 80),
    cut: form.get("cut") === "1", assets, background: form.get("background") === "1",
    image: null,
  };
  let bytes = 0;
  if (hasImage) {
    const name = "input." + (ext(image.name) || image.type.split("/")[1]).replace("jpeg", "jpg");
    await store.put(env, `jobs/${id}/in/${name}`, await image.arrayBuffer(), image.type);
    params.image = name;
    bytes = image.size;
  }
  const now = Date.now();
  const total = mode === "split" ? assets.length + (params.background ? 1 : 0) : prompts.length;
  await env.DB.prepare("INSERT INTO jobs (id, owner, created, updated, mode, params, status, message, done, total, files, bytes) VALUES (?,?,?,?,?,?, 'queued', 'Đang chờ máy tạo ảnh', 0, ?, '[]', ?)")
    .bind(id, s.n, now, now, mode, JSON.stringify(params), total, bytes).run();
  return json({ ok: true, job: view(await env.DB.prepare("SELECT * FROM jobs WHERE id = ?").bind(id).first()) });
}

async function listJobs(env, s) {
  const since = Date.now() - TTL_MS;
  const q = s.a
    ? env.DB.prepare("SELECT * FROM jobs WHERE created > ? ORDER BY created DESC LIMIT 200").bind(since)
    : env.DB.prepare("SELECT * FROM jobs WHERE created > ? AND lower(owner) = lower(?) ORDER BY created DESC LIMIT 200").bind(since, s.n);
  return json({ ok: true, jobs: (await q.all()).results.map(view) });
}

async function oneJob(env, s, id) {
  const row = await env.DB.prepare("SELECT * FROM jobs WHERE id = ?").bind(id).first();
  if (!row || !owns(s, row) || row.created < Date.now() - TTL_MS) return fail("Không tìm thấy đơn (có thể đã quá 3 ngày hoặc bị xoá).", 404);
  return json({ ok: true, job: view(row) });
}

// Hook.MD: hướng dẫn cho Claude của bạn bè, điền địa chỉ + tên + khoá API của chính họ.
async function hook(req, env, s) {
  const r = await env.ASSETS.fetch(new Request(new URL("/hook.template.md", req.url)));
  if (!r.ok) return fail("Chưa có tệp hướng dẫn.", 404);
  const text = (await r.text())
    .replaceAll("{{URL}}", new URL(req.url).origin)
    .replaceAll("{{NAME}}", s.n)
    .replaceAll("{{TOKEN}}", await makeToken(env, s.n, s.a, API_TOKEN_S));
  return new Response(text, { headers: {
    "content-type": "text/markdown; charset=utf-8", "content-disposition": 'attachment; filename="Hook.MD"', "cache-control": "no-store" } });
}

async function deleteJob(env, s, id) {
  const row = await env.DB.prepare("SELECT * FROM jobs WHERE id = ?").bind(id).first();
  if (!row || !owns(s, row)) return fail("Không tìm thấy đơn.", 404);
  if (row.status === "running") return fail("Đơn đang được tạo, chưa huỷ được.", 409);
  await store.delPrefix(env, `jobs/${id}/`);
  await env.DB.prepare("DELETE FROM jobs WHERE id = ?").bind(id).run();
  return json({ ok: true });
}

async function download(req, env, s, id, file) {
  const row = await env.DB.prepare("SELECT * FROM jobs WHERE id = ?").bind(id).first();
  if (!row || !owns(s, row) || row.created < Date.now() - TTL_MS) return fail("Tệp không còn (đã quá 3 ngày hoặc bị xoá).", 404);
  const name = cleanName(file);
  const known = JSON.parse(row.files || "[]").some(f => f.name === name || f.thumb === name) || zipsOf(row).includes(name);
  if (!known) return fail("Không tìm thấy tệp.", 404);
  const obj = await store.get(env, `jobs/${id}/out/${name}`);
  if (!obj) return fail("Tệp không còn.", 404);
  const inline = new URL(req.url).searchParams.get("inline") === "1";
  const ascii = name.replace(/[^\x20-\x7e]/g, "_").replace(/"/g, "");
  return new Response(obj.body, {
    headers: {
      "content-type": TYPES[ext(name)] || "application/octet-stream",
      "content-disposition": `${inline ? "inline" : "attachment"}; filename="${ascii}"; filename*=UTF-8''${encodeURIComponent(name)}`,
      "cache-control": "private, max-age=86400",
      "x-content-type-options": "nosniff",
    },
  });
}

// ---------------------------------------------------------------- máy tạo ảnh
async function beat(env) {
  await env.DB.prepare("INSERT INTO meta (k, v) VALUES ('agent_seen', ?) ON CONFLICT(k) DO UPDATE SET v = excluded.v").bind(String(Date.now())).run();
}

async function agent(req, env, parts) {
  const auth = req.headers.get("authorization") || "";
  if (!env.AGENT_TOKEN || !(await same(auth, `Bearer ${env.AGENT_TOKEN}`))) return fail("Sai khoá máy tạo ảnh.", 401);
  const [action, id, file] = parts;
  const now = Date.now();
  if (action === "claim" && req.method === "POST") {
    await beat(env);
    const row = await env.DB.prepare(
      "UPDATE jobs SET status = 'running', message = 'Máy tạo ảnh đã nhận đơn', updated = ? WHERE id = (SELECT id FROM jobs WHERE status = 'queued' AND created > ? ORDER BY created LIMIT 1) RETURNING *")
      .bind(now, now - TTL_MS).first();
    return json({ ok: true, job: row ? view(row) : null });
  }
  if (action === "requeue" && req.method === "POST") {
    await env.DB.prepare("UPDATE jobs SET status = 'queued', message = 'Đang chờ máy tạo ảnh (làm lại)', updated = ? WHERE status = 'running'").bind(now).run();
    return json({ ok: true });
  }
  const row = id && (await env.DB.prepare("SELECT * FROM jobs WHERE id = ?").bind(id).first());
  if (!row) return fail("Không có đơn này (có thể đã bị huỷ).", 404);
  if (action === "in" && req.method === "GET") {
    const obj = await store.get(env, `jobs/${id}/in/${cleanName(file)}`);
    return obj ? new Response(obj.body) : fail("Không có tệp.", 404);
  }
  if (action === "out" && req.method === "PUT") {
    const data = await req.arrayBuffer();
    if (data.byteLength > MAX_OUT) return fail("Tệp quá 25 MB.", 413);
    if ((await usedBytes(env)) + data.byteLength > maxBytes(env)) return fail("Kho ảnh đầy.", 507);
    const name = cleanName(file);
    await store.put(env, `jobs/${id}/out/${name}`, data, TYPES[ext(name)] || "application/octet-stream");
    await env.DB.prepare("UPDATE jobs SET bytes = bytes + ?, updated = ? WHERE id = ?").bind(data.byteLength, now, id).run();
    return json({ ok: true });
  }
  let body = {};
  try { body = await req.json(); } catch { /* rỗng */ }
  if (action === "progress" && req.method === "POST") {
    await beat(env);
    await env.DB.prepare("UPDATE jobs SET message = ?, done = ?, total = ?, updated = ? WHERE id = ?")
      .bind(String(body.message || "").slice(0, 300), Number(body.done) || 0, Number(body.total) || row.total, now, id).run();
    return json({ ok: true, cancelled: row.status === "cancelled" });
  }
  if (action === "finish" && req.method === "POST") {
    const status = ["done", "partial", "error"].includes(body.status) ? body.status : "error";
    const files = (Array.isArray(body.files) ? body.files : []).map(f => ({
      name: cleanName(f.name), size: Number(f.size) || 0, thumb: f.thumb ? cleanName(f.thumb) : null,
      idx: Number(f.idx) || 0, kind: f.kind === "cut" ? "cut" : "main",
    }));
    const zips = (Array.isArray(body.zips) ? body.zips : []).map(z => cleanName(z)).slice(0, 40);
    await env.DB.prepare("UPDATE jobs SET status = ?, message = ?, files = ?, zip = ?, done = ?, updated = ? WHERE id = ?")
      .bind(status, String(body.message || "").slice(0, 500), JSON.stringify(files), zips.length ? JSON.stringify(zips) : null,
        files.filter(f => f.kind === "main").length, now, id).run();
    return json({ ok: true });
  }
  return fail("Không có lệnh này.", 404);
}

// ---------------------------------------------------------------- dọn dẹp
async function cleanup(env) {
  const old = (await env.DB.prepare("SELECT id FROM jobs WHERE created < ?").bind(Date.now() - TTL_MS).all()).results;
  for (const { id } of old) {
    if (env.BUCKET) await store.delPrefix(env, `jobs/${id}/`);     // KV tự hết hạn theo TTL
    await env.DB.prepare("DELETE FROM jobs WHERE id = ?").bind(id).run();
  }
  await env.DB.prepare("DELETE FROM fails WHERE ts < ?").bind(Date.now() - 86_400_000).run();
}

export default {
  async fetch(req, env) {
    const url = new URL(req.url);
    const parts = url.pathname.split("/").filter(Boolean).map(decodeURIComponent);
    const origin = req.headers.get("origin");
    if (req.method !== "GET" && origin && new URL(origin).host !== url.host && parts[1] !== "agent") return fail("Sai nguồn gửi.", 403);
    try {
      if (parts[0] === "api") {
        if (parts[1] === "agent") return await agent(req, env, parts.slice(2));
        if (parts[1] === "login" && req.method === "POST") return await login(req, env);
        if (parts[1] === "logout") return json({ ok: true }, 200, { "set-cookie": "sid=; Path=/; HttpOnly; Secure; SameSite=Lax; Max-Age=0" });
        const s = await session(req, env);
        if (!s) return fail("Chưa đăng nhập.", 401);
        if (parts[1] === "me") return json({ ok: true, name: s.n, admin: s.a });
        if (parts[1] === "status") {
          const seen = Number((await env.DB.prepare("SELECT v FROM meta WHERE k = 'agent_seen'").first())?.v || 0);
          const q = await env.DB.prepare("SELECT COUNT(*) AS n FROM jobs WHERE status = 'queued'").first();
          return json({ ok: true, agent_online: Date.now() - seen < AGENT_ONLINE_MS, agent_seen: seen, queued: q.n });
        }
        if (parts[1] === "jobs" && parts.length === 2 && req.method === "POST") return await createJob(req, env, s);
        if (parts[1] === "jobs" && parts.length === 2 && req.method === "GET") return await listJobs(env, s);
        if (parts[1] === "jobs" && parts.length === 3 && req.method === "DELETE") return await deleteJob(env, s, parts[2]);
        if (parts[1] === "jobs" && parts.length === 3 && req.method === "GET") return await oneJob(env, s, parts[2]);
        if (parts[1] === "token") return json({ ok: true, token: await makeToken(env, s.n, s.a, API_TOKEN_S) });
        if (parts[1] === "hook") return await hook(req, env, s);
        return fail("Không có đường dẫn này.", 404);
      }
      if (parts[0] === "f" && parts.length === 3 && req.method === "GET") {
        const s = await session(req, env);
        if (!s) return fail("Chưa đăng nhập.", 401);
        return await download(req, env, s, parts[1], parts[2]);
      }
      return env.ASSETS.fetch(req);
    } catch (e) {
      console.error(e && e.stack || e);
      return fail("Lỗi máy chủ, thử lại sau.", 500);
    }
  },
  async scheduled(_ev, env) { await cleanup(env); },
};
