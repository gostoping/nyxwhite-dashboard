#!/usr/bin/env python3
"""NYX WHITE DIRECTOR 에이전트

Supabase(중앙 기록 창고)만 바라보고 일합니다.
- 15초마다 "살아 있음" 신호를 보내고, 대시보드에서 누른 명령(연결 시험·재시작·업데이트)을 받아 처리합니다.
- 일시정지가 아니면 작업 대기열에서 이 에이전트가 할 수 있는 일을 가져가 처리합니다.
  제작: 작가실 정리 → 감독 컷 설계(대본감수 포함) → [대표 승인] Seedance 생성 → 영상 감수 → 집 윈도우 보관(씬 폴더)
- 컴퓨터가 잠들지 않게 막습니다(화면은 꺼져도 됨).
- 10분마다 GitHub에 새 버전이 있는지 확인하고, 있으면 하던 일을 마친 뒤 스스로 업데이트합니다.
  새 버전이 시작에 계속 실패하면 이전 버전으로 되돌립니다.
표준 라이브러리만 씁니다. 설정은 같은 폴더의 config.json(설치할 때 자동 생성)에 있습니다.
"""
VERSION = "1.70.1"

import base64
import glob
import hashlib
import math
import json
import os
import platform
import random
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
import uuid
from datetime import datetime

try:  # 콘솔 문자 코드가 달라도 기록 때문에 멈추지 않게
    sys.stdout.reconfigure(errors="replace")
except Exception:
    pass

HOME = os.path.dirname(os.path.abspath(__file__))
PENDING = os.path.join(HOME, "update_pending.json")
PREV = os.path.join(HOME, "agent.py.prev")


def _rollback_if_broken():
    """업데이트 직후 시작이 3번 넘게 실패하면 이전 버전으로 되돌린다."""
    try:
        if not os.path.exists(PENDING):
            return
        with open(PENDING, encoding="utf-8") as f:
            st = json.load(f)
        st["tries"] = int(st.get("tries", 0)) + 1
        if st["tries"] > 3 and os.path.exists(PREV):
            os.replace(PREV, os.path.join(HOME, "agent.py"))
            os.remove(PENDING)
            with open(os.path.join(HOME, "rollback.json"), "w", encoding="utf-8") as f:
                json.dump({"from": st.get("version"), "at": time.time()}, f)
            sys.exit(0)  # 자동 시작 장치가 이전 버전으로 다시 켠다
        with open(PENDING, "w", encoding="utf-8") as f:
            json.dump(st, f)
    except SystemExit:
        raise
    except Exception:
        pass


_rollback_if_broken()
with open(os.path.join(HOME, "config.json"), encoding="utf-8-sig") as f:
    CFG = json.load(f)
URL = CFG["url"].rstrip("/")
KEY = CFG["key"]
TOKEN = CFG["token"]
PLATFORM = "mac" if sys.platform == "darwin" else "windows" if os.name == "nt" else "linux"
BEAT_SECONDS = int(CFG.get("beat_seconds", 15))
UPDATE_URL = CFG.get("update_url", "https://raw.githubusercontent.com/gostoping/nyxwhite-dashboard/main/agent/agent.py")
UPDATE_EVERY = int(CFG.get("update_every_seconds", 600))
LOG_PATH = os.path.join(HOME, "agent.log")
STARTED = datetime.now().isoformat(timespec="seconds")

# 이 에이전트가 처리할 수 있는 작업 종류. 기능이 늘면 여기에 추가됩니다.
HANDLERS = {}


def job(name):
    def wrap(fn):
        HANDLERS[name] = fn
        return fn
    return wrap


# ------------------------------------------------------------------ 기록
def log(msg):
    line = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}"
    print(line, flush=True)
    try:
        if os.path.exists(LOG_PATH) and os.path.getsize(LOG_PATH) > 2_000_000:
            os.replace(LOG_PATH, LOG_PATH + ".old")
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


# ------------------------------------------------------------------ 창고 연결
DEVICE_ID = None


def rpc(fn, **args):
    headers = {"apikey": KEY, "Content-Type": "application/json", "Accept": "application/json"}
    if not KEY.startswith("sb_"):  # 예전 형식(anon JWT) 키는 Authorization에도 넣는다
        headers["Authorization"] = "Bearer " + KEY
    if DEVICE_ID:
        headers["x-device-id"] = DEVICE_ID
    req = urllib.request.Request(f"{URL}/rest/v1/rpc/{fn}", data=json.dumps(args).encode("utf-8"),
                                 method="POST", headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            body = r.read()
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")
        try:
            detail = json.loads(detail).get("message", detail)
        except Exception:
            pass
        raise RuntimeError(f"{fn}: {detail}") from None
    return json.loads(body) if body else None


def download(path):
    with urllib.request.urlopen(f"{URL}/storage/v1/object/public/agent/{path}?t={int(time.time())}", timeout=60) as r:
        return r.read()


def ver_tuple(v):
    try:
        return tuple(int(x) for x in str(v).split("."))
    except ValueError:
        return (0,)


def fetch_latest():
    """최신 agent.py 내용과 버전을 가져온다. GitHub 우선, 실패하면 Supabase 저장소."""
    errors = []
    for src in ("github", "storage"):
        try:
            if src == "github":
                req = urllib.request.Request(UPDATE_URL, headers={"Cache-Control": "no-cache"})
                with urllib.request.urlopen(req, timeout=60) as r:
                    code = r.read()
            else:
                code = download("agent.py")
            text = code.decode("utf-8")
            compile(text, "agent.py", "exec")  # 문법이 깨진 파일이면 쓰지 않는다
            ver = next((l.split("=", 1)[1].strip().strip('"') for l in text.splitlines() if l.startswith("VERSION =")), None)
            if ver:
                return code, ver, src
        except Exception as e:
            errors.append(f"{src}: {e}")
    raise RuntimeError("최신 버전 확인 실패 (" + "; ".join(errors) + ")")


def install_update(code, new_ver):
    """새 버전으로 바꾸고, 이전 버전은 되돌리기용으로 보관한다."""
    me = os.path.join(HOME, "agent.py")
    with open(me, "rb") as f:
        old = f.read()
    with open(PREV, "wb") as f:
        f.write(old)
    tmp = me + ".new"
    with open(tmp, "wb") as f:
        f.write(code)
    os.replace(tmp, me)
    with open(PENDING, "w", encoding="utf-8") as f:
        json.dump({"version": new_ver, "from": VERSION, "tries": 0}, f)


LAST_CHECK = 0.0
LATEST_SEEN = None


def check_update(force=False):
    """새 버전이 있으면 설치하고 True를 돌려준다(호출한 쪽이 재시작)."""
    global LAST_CHECK, LATEST_SEEN
    if not force and time.time() - LAST_CHECK < UPDATE_EVERY:
        return None
    LAST_CHECK = time.time()
    code, ver, src = fetch_latest()
    LATEST_SEEN = ver
    if ver_tuple(ver) <= ver_tuple(VERSION):
        return None
    try:  # 시작에 실패해 되돌렸던 버전은 다시 받지 않는다(더 새 버전이 나오면 받음)
        with open(os.path.join(HOME, "rollback.json"), encoding="utf-8") as f:
            if json.load(f).get("from") == ver and not force:
                return None
    except Exception:
        pass
    install_update(code, ver)
    log(f"자동 업데이트: v{VERSION} → v{ver} ({src})")
    return ver


# ------------------------------------------------------------------ 비용 기록
# 모든 유료 호출은 반드시 log_cost로 남긴다. 결과가 정해지면 set_cost_outcome으로
# success(최종 결과에 쓰임) / failed(버려진 시도) / hold(보류) 를 표시한다.
PRICES = {"at": 0, "krw_per_usd": None, "prices": []}


def price(provider, model, unit):
    """단가표에서 달러 단가를 찾는다(10분마다 새로 읽음). 없으면 None."""
    if time.time() - PRICES["at"] > 600:
        try:
            pb = rpc("agent_price_book", p_token=TOKEN) or {}
            PRICES.update(at=time.time(), krw_per_usd=pb.get("krw_per_usd"), prices=pb.get("prices") or [])
        except Exception as e:
            log(f"단가표 읽기 실패: {e}")
    for p in PRICES["prices"]:
        if p.get("provider") == provider and p.get("model") == model and p.get("unit") == unit:
            return float(p["usd"]) if p.get("usd") is not None else None
    return None


def estimate_usd(provider, model, qty):
    """사용량(qty)과 단가표로 달러 비용을 계산한다. 단가가 없으면 None."""
    total, known = 0.0, False
    pairs = [("seconds", "per_second", 1), ("images", "per_image", 1), ("calls", "per_call", 1),
             ("input_tokens", "per_1m_input_tokens", 1e-6), ("output_tokens", "per_1m_output_tokens", 1e-6),
             ("characters", "per_1k_characters", 1e-3)]   # 12/16: ElevenLabs 대사 읽기는 글자 수로
    for key, unit, scale in pairs:
        if qty.get(key):
            u = price(provider, model, unit)
            if u is not None:
                total += u * float(qty[key]) * scale
                known = True
    return round(total, 6) if known else None


def log_cost(stage, provider, model, qty, *, episode_id=None, scene_no=None, cut_id=None, attempt_no=None,
             usd=None, outcome="pending", job_id=None, note=None):
    """비용 한 줄을 기록하고 그 id를 돌려준다. 기록 실패가 작업을 멈추지는 않는다."""
    try:
        if usd is None:
            usd = estimate_usd(provider, model, qty or {})
        return rpc("agent_log_cost", p_token=TOKEN, p_cost={
            "stage": stage, "provider": provider, "model": model, "qty": qty, "usd": usd,
            "episode_id": episode_id, "scene_no": scene_no, "cut_id": cut_id, "attempt_no": attempt_no,
            "outcome": outcome, "job_id": job_id, "note": note})
    except Exception as e:
        log(f"비용 기록 실패: {e}")
        return None


def hf_cost_start(model, qty, what):
    """Higgsfield가 요청을 받은 순간(=돈이 나갈 수 있는 순간) 한 줄 기록. 끝나면 hf_cost_end로 성공·실패 표시.
    예전엔 성공한 것만 적어서, 실패·거절·시간 초과로 버려진 시도의 비용이 장부에 안 남았다."""
    t = CURRENT.get("task") or {}
    return log_cost("keyframe", "higgsfield", model, qty, episode_id=t.get("episode_id"), scene_no=t.get("scene_no"),
                    job_id=t.get("id"), outcome="pending", note=what)


def hf_cost_end(cid, ok, reason=None):
    if cid:
        set_cost_outcome([cid], "success" if ok else "failed",
                         None if ok else f"Higgsfield {reason} (돌려받았는지는 Higgsfield 콘솔 사용 내역에서 확인)"[:300], None if ok else "tool")


def set_cost_outcome(ids, outcome, reason=None, cause=None):
    ids = [i for i in (ids or []) if i]
    if not ids:
        return 0
    try:
        return rpc("agent_set_cost_outcome", p_token=TOKEN, p_ids=ids, p_outcome=outcome, p_reason=reason, p_cause=cause)
    except Exception as e:
        log(f"비용 결과 기록 실패: {e}")
        return 0


# ------------------------------------------------------------------ API 키
def secrets(*names):
    """대표가 대시보드에 등록한 API 키를 꺼낸다. 키는 기록이나 화면에 절대 남기지 않는다."""
    return rpc("agent_get_secrets", p_token=TOKEN, p_names=list(names)) or {}


def http_json(url, headers, method="GET", body=None, timeout=60):
    req = urllib.request.Request(url, data=json.dumps(body).encode() if body is not None else None, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw)
        except Exception:
            return e.code, {"raw": raw[:300].decode("utf-8", "replace")}


def http_sse_message(url, headers, body, idle=180):
    """Claude 답을 스트리밍으로 받는다(긴 답도 HTTP 시간 제한에 안 걸리고, 인터넷이 끊기면 idle초 안에 알아챔).
    돌려주는 모양은 스트리밍이 아닌 답과 같다: (상태 코드, {"content": [{"type": "text", "text": ...}], "usage": {...}, "stop_reason": ...})."""
    req = urllib.request.Request(url, data=json.dumps({**body, "stream": True}).encode(), method="POST", headers=headers)
    try:
        r = urllib.request.urlopen(req, timeout=idle)   # timeout은 읽기 한 번마다 적용 → 조용히 끊긴 연결을 idle초 안에 끊는다
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw)
        except Exception:
            return e.code, {"raw": raw[:300].decode("utf-8", "replace")}
    parts, usage, stop, err, ev = [], {}, None, None, None
    with r:
        for line in r:
            line = line.decode("utf-8", "replace").rstrip("\r\n")
            if line.startswith("event:"):
                ev = line[6:].strip()
                continue
            if not line.startswith("data:"):
                continue
            try:
                d = json.loads(line[5:].strip())
            except Exception:
                continue
            t = d.get("type") or ev
            if t == "message_start":
                usage.update((d.get("message") or {}).get("usage") or {})
            elif t == "content_block_delta" and (d.get("delta") or {}).get("type") == "text_delta":
                parts.append(d["delta"].get("text") or "")
            elif t == "message_delta":
                stop = (d.get("delta") or {}).get("stop_reason") or stop
                usage.update({k: v for k, v in (d.get("usage") or {}).items() if v is not None})
            elif t == "error":
                err = d.get("error") or d
            elif t == "message_stop":
                break
    if err:
        et = (err or {}).get("type") or ""
        return (529 if "overloaded" in et else 500 if "api_error" in et else 400), {"error": err}
    if stop is None:
        raise RuntimeError("Claude 스트리밍이 끝나기 전에 연결이 끊겼습니다")
    return 200, {"content": [{"type": "text", "text": "".join(parts)}], "usage": usage, "stop_reason": stop}


def higgsfield_cred(k):
    """Higgsfield 인증 값 (ID, Secret). 한 칸에 'ID:Secret'을 통째로 넣은 경우, 앞에 'Key '가 붙은 경우도 받아 준다."""
    def clean(v):
        v = (v or "").strip().strip('"\'').strip()
        if v.lower().startswith("key "):
            v = v[4:].strip()
        return v
    hid, hsec = clean(k.get("higgsfield_key_id")), clean(k.get("higgsfield_key_secret"))
    for v in (hid, hsec):
        if ":" in v and len(v.split(":", 1)[1]) > 8:
            i, s2 = v.split(":", 1)
            return i.strip(), s2.strip()
    return (hid, hsec) if hid and hsec else None


HF_BASES = ["https://platform.higgsfield.ai", "https://api.higgsfield.ai"]


def higgsfield_probe(cred):
    """주소 2곳 x 인증 방식 2가지로 인증만 확인한다(없는 요청 번호의 상태 조회, 비용 없음).
    통과한 조합을 hf_auth.json에 기억해 이후 영상 생성에 쓴다."""
    hid, hsec = cred
    schemes = [("key", {"Authorization": f"Key {hid}:{hsec}"}),
               ("legacy", {"hf-api-key": hid, "hf-secret": hsec})]
    tried = []
    for base in HF_BASES:
        for name, h in schemes:
            try:
                code, data = http_json(f"{base}/requests/00000000-0000-0000-0000-000000000000/status",
                                       {**h, "Accept": "application/json"}, timeout=20)
            except Exception as e:
                code, data = 0, {"detail": type(e).__name__}
            if code not in (401, 403) and code:
                try:
                    open(os.path.join(HOME, "hf_auth.json"), "w").write(json.dumps({"base": base, "scheme": name}))
                except Exception:
                    pass
                return True, f"{base.split('//')[1]} · {name} · 응답 {code}"
            hint = ""
            if isinstance(data, dict):
                hint = str(data.get("detail") or data.get("message") or data.get("error") or data.get("raw") or "")[:80]
            tried.append(f"{base.split('//')[1]}/{name}={code}{(' ' + hint) if hint else ''}")
    return False, "; ".join(tried)


def elevenlabs_check(el):
    """ElevenLabs 키 확인. 권한이 좁게 묶인 키도 있어 여러 곳을 물어보고, 거절 이유를 그대로 보여 준다."""
    tried = []
    for path, label in (("/v1/user/subscription", "구독"), ("/v1/models", "모델"), ("/v1/voices?page_size=1", "목소리")):
        try:
            code, data = http_json("https://api.elevenlabs.io" + path, {"xi-api-key": el, "Accept": "application/json"}, timeout=30)
        except Exception as e:
            code, data = 0, {"detail": str(e)}
        if code == 200:
            if label == "구독" and isinstance(data, dict):
                left = max(0, int(data.get("character_limit") or 0) - int(data.get("character_count") or 0))
                return f"ElevenLabs: 연결 정상 (요금제 {data.get('tier', '?')}, 남은 크레딧 {left:,})"
            return f"ElevenLabs: 연결 정상 ({label} 확인. 구독 정보는 키 권한에 없어 못 읽음)"
        det = (data or {}).get("detail") if isinstance(data, dict) else None
        reason = (det.get("status") or det.get("message")) if isinstance(det, dict) else (det or "")
        tried.append(f"{label} {code}{(' ' + str(reason)[:60]) if reason else ''}")
    return "ElevenLabs: 키가 맞지 않음 [" + "; ".join(tried) + f"] (키 {len(el)}자)"


def test_keys():
    """키가 맞는지 비용 없이 확인한다(생성 요청을 보내지 않음)."""
    k = secrets("anthropic_api_key", "higgsfield_key_id", "higgsfield_key_secret", "elevenlabs_api_key")
    out = []
    a = k.get("anthropic_api_key")
    if not a:
        out.append("Claude: 키 미등록")
    else:
        code, data = http_json("https://api.anthropic.com/v1/models?limit=20",
                               {"x-api-key": a, "anthropic-version": "2023-06-01"})
        if code == 200:
            ids = [m.get("id") for m in (data or {}).get("data", [])]
            out.append(f"Claude: 연결 정상 (모델 {len(ids)}개 확인)")
        else:
            msg = ((data or {}).get("error") or {}).get("message") if isinstance(data, dict) else ""
            out.append(f"Claude: 실패 {code} {msg or ''}".strip())
    cred = higgsfield_cred(k)
    if not cred:
        out.append("Higgsfield: 키 미등록")
    else:
        ok, detail = higgsfield_probe(cred)
        out.append(f"Higgsfield: 인증 통과 ({detail})" if ok
                   else f"Higgsfield: 키가 맞지 않음 (401) [ID {len(cred[0])}자 · Secret {len(cred[1])}자] {detail}")
    el = (k.get("elevenlabs_api_key") or "").strip().strip('"\'')
    if el:
        out.append(elevenlabs_check(el))
    return " / ".join(out), all("실패" not in o and "맞지 않음" not in o and "미등록" not in o for o in out)


# ------------------------------------------------------------------ 잠자기 방지
def keep_awake():
    try:
        if PLATFORM == "mac":
            # -i 유휴 잠자기, -m 디스크, -s 전원 연결 시 시스템 잠자기를 막는다. 화면(-d)은 꺼져도 됨.
            subprocess.Popen(["caffeinate", "-ims", "-w", str(os.getpid())],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        elif PLATFORM == "windows":
            import ctypes
            ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001
            ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)
        log("잠자기 방지 켜짐 (화면은 꺼질 수 있음)")
    except Exception as e:
        log(f"잠자기 방지 실패: {e}")


# ------------------------------------------------------------------ 대시보드 명령
class Restart(Exception):
    pass


def handle_command(cmd):
    cid, name = cmd["id"], cmd["command"]
    log(f"명령 받음: {name}")
    try:
        if name == "ping":
            rpc("agent_command_done", p_token=TOKEN, p_id=cid, p_ok=True,
                p_result=f"응답 정상 · {socket.gethostname()} · {platform.system()} {platform.release()} · v{VERSION}")
        elif name == "test_keys":
            msg, ok = test_keys()
            rpc("agent_command_done", p_token=TOKEN, p_id=cid, p_ok=ok, p_result=msg)
        elif name == "restart":
            rpc("agent_command_done", p_token=TOKEN, p_id=cid, p_ok=True, p_result="재시작합니다")
            raise Restart()
        elif name == "update":
            new_ver = check_update(force=True)
            if not new_ver:
                rpc("agent_command_done", p_token=TOKEN, p_id=cid, p_ok=True,
                    p_result=f"이미 최신 버전입니다 (v{VERSION}, 확인한 최신 v{LATEST_SEEN})")
                return
            rpc("agent_command_done", p_token=TOKEN, p_id=cid, p_ok=True, p_result=f"v{VERSION} → v{new_ver} 업데이트, 재시작합니다")
            raise Restart()
        else:
            rpc("agent_command_done", p_token=TOKEN, p_id=cid, p_ok=False, p_result=f"모르는 명령: {name}")
    except Restart:
        raise
    except Exception as e:
        log(f"명령 실패: {name}: {e}")
        rpc("agent_command_done", p_token=TOKEN, p_id=cid, p_ok=False, p_result=str(e)[:500])


# ------------------------------------------------------------------ 작업
@job("ping")
def do_ping(j):
    return f"연결 시험 완료 ({socket.gethostname()})"


def run_job(j):
    jid, jtype = j["id"], j["type"]
    log(f"작업 시작: {jtype} ({jid})")
    try:
        HANDLERS[jtype](j)
        rpc("agent_finish_job", p_token=TOKEN, p_job=jid, p_ok=True, p_error=None)
        log(f"작업 완료: {jtype}")
    except Exception as e:
        log(f"작업 실패: {jtype}: {e}\n{traceback.format_exc()}")
        rpc("agent_finish_job", p_token=TOKEN, p_job=jid, p_ok=False, p_error=str(e)[:1000])


# ------------------------------------------------------------------ 제작 파이프라인
# 작가실 → 감독(컷 설계) → 감정감수자 → [대표 생성 승인] → Seedance 생성 → 영상감수자·평가 → 윈도우 보관
# 돈이 드는 영상 생성은 대표가 대시보드에서 승인한 컷만 한다(서버에서도 막혀 있음).

TASKS = {}


def ts_of(v):
    """DB 시각 문자열 → 초. 소수점 자리 수가 달라도(파이썬 3.10 이하) 읽는다. 못 읽으면 None."""
    m = re.match(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d+))?(Z|[+-]\d\d:?\d\d)?", str(v or "").replace(" ", "T"))
    if not m:
        return None
    tz = (m.group(3) or "+00:00").replace("Z", "+00:00")
    if len(tz) == 5:
        tz = tz[:3] + ":" + tz[3:]
    try:
        return datetime.fromisoformat(m.group(1) + tz).timestamp() + float("0." + (m.group(2) or "0"))
    except Exception:
        return None


def waited(t):
    """이 일이 대기열에 들어온 뒤 지난 초(기다림 한도용 — '잠시 뒤 다시'는 시도 횟수에 세지 않으므로). 모르면 '오래됨'으로 본다."""
    c = ts_of(t.get("created_at"))
    return time.time() - c if c else 10 ** 9


class Retry(Exception):
    """지금은 할 수 없고 잠시 뒤 다시: 작업을 대기열로 돌려놓는다."""
    def __init__(self, seconds, why):
        super().__init__(why)
        self.seconds, self.why = seconds, why


def task(name):
    def wrap(fn):
        TASKS[name] = fn
        return fn
    return wrap


class _Current(threading.local):
    """작업 상태는 스레드마다 따로(긴 일 줄과 짧은 일 줄이 함께 돌아도 진행 문구·비용 기록이 섞이지 않게)."""
    def __init__(self):
        self.d = {"task": None}

    def get(self, k, default=None):
        return self.d.get(k, default)

    def __getitem__(self, k):
        return self.d[k]

    def __setitem__(self, k, v):
        self.d[k] = v


CURRENT = _Current()
# 짧은 바이블 일은 긴 일(컷 설계·영상)과 따로 줄을 서서 바로 처리한다(컷 설계 중에도 고쳐쓰기 반영이 기다리지 않게)
QUICK_KINDS = ["bible_prompt", "coord_review", "photo_describe", "balance_check", "gpt_cast", "auto_run"]
# 바이블 사진(Higgsfield 후보·얼굴 학습)도 영상 생성·컷 설계 뒤에 줄 서지 않게 따로
PHOTO_KINDS = ["photo_design", "photo_set"]
QUICK = {"busy": None, "photo": None, **{f"busy{i}": None for i in range(8)}, **{f"photo{i}": None for i in range(4)},
         **{f"gen{i}": None for i in range(4)}, **{f"prep{i}": None for i in range(4)},
         **{f"work{i}": None for i in range(4)}, **{f"heavy{i}": None for i in range(2)},
         **{f"design{i}": None for i in range(3)}, **{f"voice{i}": None for i in range(3)}}   # 줄 이름을 미리 다 만들어 둔다(동시에 고치다 깨지지 않게)
PULSE = {"last": 0.0, "restart": False}


FLAGS = ("paused", "started", "draining")


def lane(kinds, slot, label):
    QUICK.setdefault(slot, None)
    idle = 0
    while True:
        try:
            # 업데이트·재시작을 기다리는 중(draining)에는 새 일을 집지 않는다 — 집었다가 재시작에 끊기면 영상 생성이 두 번 돈다
            if not QUICK.get("paused") and not QUICK.get("draining"):
                tk = rpc("agent_claim_task", p_token=TOKEN, p_kinds=kinds, p_platform=PLATFORM)
                if tk and tk.get("id"):
                    idle = 0
                    QUICK[slot] = tk["kind"]
                    try:
                        run_task(tk)
                    finally:
                        QUICK[slot] = None
                    continue
        except Exception as e:
            log(f"{label} 오류: {e}")
        # 일이 없으면 점점 덜 자주 묻는다(5→10→20초): 줄이 컴퓨터마다 20개 가까이라 5초마다 묻는 것만으로 DB 요청이 하루 수백만 번이었다(12/1 DB 느려짐)
        idle = min(idle + 1, 3)
        time.sleep(min(20, 5 * (2 ** (idle - 1))) + random.random() * 2)


def quick_lane():
    lane(QUICK_KINDS, "busy", "짧은 일 줄")


QUICK_WORKERS = 4   # 바이블 반영·코디네이터 감수는 4개를 동시에(병렬)
GEN_KINDS = ["generate"]   # 영상 생성은 Higgsfield를 기다리는 시간이 대부분 → 3개 동시에
PREP_KINDS = ["prep_cut"]  # 컷 장면 사진 준비 2개 동시에
HEAVY_KINDS = ["assemble", "upscale"]   # 컴퓨터를 많이 쓰는 ffmpeg 일은 1개씩
DESIGN_KINDS = ["director", "writers_room"]   # 컷 설계·작가실은 전용 줄 2개: 목소리·감수 일이 몰려도 기다리지 않게
VOICE_KINDS = ["voice_cast", "voice_design", "voice_save"]   # ElevenLabs를 기다리는 목소리 일은 따로 2개
WORK_WORKERS = 3   # 그 밖의 일(감독 컷 설계·작가실·감수·보관·목소리·배경음악 등)은 3개 동시에 — 예전엔 본체 혼자 하나씩 해서 밀렸음


def work_kinds():
    return sorted(k for k in TASKS if k not in QUICK_KINDS + PHOTO_KINDS + GEN_KINDS + PREP_KINDS + HEAVY_KINDS + DESIGN_KINDS + VOICE_KINDS)


def parallel(fns, workers=4):
    """함수 여러 개를 동시에 돌린다(지금 작업의 진행 문구·비용 기록 맥락은 그대로 넘김). 결과는 순서대로, 예외는 그 자리에 담아 돌려준다."""
    task = CURRENT.get("task")
    out = [None] * len(fns)

    def wrap(i, f):
        CURRENT["task"] = task
        try:
            out[i] = f()
        except Exception as e:
            out[i] = e
    ths = []
    for i, f in enumerate(fns):
        while sum(1 for th in ths if th.is_alive()) >= workers:
            time.sleep(0.2)
        th = threading.Thread(target=wrap, args=(i, f), daemon=True)
        th.start()
        ths.append(th)
    for th in ths:
        th.join()
    return out


def lanes_busy():
    return next((v for k, v in list(QUICK.items()) if k not in FLAGS and v), None)


def drain(max_minutes=50):
    """재시작 전에 새 일 집기를 멈추고, 줄마다 하던 일이 끝날 때까지 기다린다.
    영상 생성은 Higgsfield 대기(최대 40분)+받기·감수가 있어 넉넉히 기다린다. 그래도 남으면 다시 켜진 뒤 이어서 한다(t_generate 재개)."""
    QUICK["draining"] = True
    end = time.time() + max_minutes * 60
    while time.time() < end and lanes_busy():
        time.sleep(2)
    left = lanes_busy()
    if left:
        log(f"재시작 대기 시간이 지나 하던 일({left})을 두고 재시작합니다(다시 켜진 뒤 이어서 합니다)")


def pulse():
    """살아 있음 신호를 따로 보낸다: 본체가 업데이트 대기·긴 확인 등으로 잠시 신호를 못 보내도 '에이전트 없음'으로 보이지 않게.
    재시작·업데이트 명령은 표시만 해 두고 본체가 일 사이에 처리한다."""
    while True:
        time.sleep(10)
        if time.time() - PULSE["last"] < 25:
            continue
        try:
            hb = rpc("agent_heartbeat", p_token=TOKEN, p_platform=PLATFORM, p_version=VERSION,
                     p_state="busy" if lanes_busy() else "idle", p_current_job=lanes_busy(), p_last_error=None,
                     p_info={"hostname": socket.gethostname(), "tasks": sorted(TASKS), "started_at": STARTED})
            PULSE["last"] = time.time()
            for c in hb.get("commands") or []:
                if c["command"] in ("restart", "update"):
                    PULSE["restart"] = c["command"]
                    rpc("agent_command_done", p_token=TOKEN, p_id=c["id"], p_ok=True, p_result="하던 일이 끝나면 바로 처리합니다")
                else:
                    handle_command(c)
        except Exception as e:
            log(f"살아 있음 신호 실패(다시 시도): {e}")


class TaskLost(Exception):
    """이 컴퓨터가 잠시 끊긴 사이 다른 컴퓨터가 같은 일을 다시 맡았다 → 여기서 한 결과는 버린다(덮어쓰기·이중 비용 방지)."""


def still_mine(t=None):
    """이 일이 아직 이 컴퓨터 것인가. 확인을 못 하면(옛 DB·인터넷 문제) 내 것으로 본다."""
    t = t or CURRENT.get("task")
    if not t:
        return True
    try:
        return rpc("agent_task_mine", p_token=TOKEN, p_id=t["id"]) is not False
    except Exception:
        return True


def guard_mine():
    if not still_mine():
        raise TaskLost()


NOTE_LOCK = threading.Lock()


def task_note(patch, t=None):
    """이 일(pipeline_tasks.payload)에 '어디까지 했는지'를 적는다 — 다른 컴퓨터가 이어 받으면 여기서부터 한다.
    적었으면 True. 옛 DB(함수 없음)·인터넷 문제면 False(일은 그대로 계속)."""
    t = t or CURRENT.get("task")
    if not t:
        return False
    with NOTE_LOCK:
        if t.get("payload") is None:
            t["payload"] = {}
        t["payload"].update(patch)
        try:
            ok = rpc("agent_task_note", p_token=TOKEN, p_id=t["id"], p_patch=patch)
        except Exception as ex:
            log(f"이어 하기 기록 실패(일은 계속): {str(ex)[:120]}")
            return False
    if ok is False:
        raise TaskLost()
    return True


def progress(text):
    t = CURRENT.get("task")
    log(f"  · {text}")
    if t:
        try:
            rpc("agent_task_update", p_token=TOKEN, p_id=t["id"], p_status="running", p_progress=str(text)[:300])
        except Exception:
            pass
        if time.time() - (t.get("_mine_at") or 0) > 60:   # 1분에 한 번: 다른 컴퓨터가 다시 맡았으면 바로 멈춘다
            t["_mine_at"] = time.time()
            guard_mine()


def notify(title, body, level="info"):
    try:
        rpc("agent_notify", p_token=TOKEN, p_title=title, p_body=body, p_level=level)
    except Exception as e:
        log(f"알림 실패: {e}")


# ---------------- Claude
CACHE_READ_X, CACHE_WRITE_X = 0.05, 1.25


def claude(model, system, content, *, max_tokens=8000, stage="other", episode_id=None, scene_no=None, cut_code=None, note=None):
    """Claude 호출. 시스템(지침·바이블)은 캐시해서 반복 비용을 줄인다. (글, 비용기록id)를 돌려준다."""
    body = claude_body(model, system, content, max_tokens)
    headers = claude_headers()
    end = time.time() + 30 * 60   # 한 번의 Claude 호출은 다시 시도까지 합쳐 최대 30분(일이 45분 한도를 넘겨 두 번 돌지 않게)
    for attempt in range(6):
        try:
            # 스트리밍으로 받는다: 생각(thinking) 토큰까지 max_tokens에 들어가 큰 한도가 필요하고, 긴 답이 HTTP 시간 제한·조용한 연결 끊김에 걸리지 않게
            code, data = http_sse_message("https://api.anthropic.com/v1/messages", headers, body, idle=180)
        except Exception as e:
            code, data = 0, {"error": {"message": str(e)}}
        if code == 200:
            break
        msg = ((data or {}).get("error") or {}).get("message", "") if isinstance(data, dict) else ""
        if code in (0, 408, 429, 500, 502, 503, 504, 529) and attempt < 5 and time.time() + 70 < end:
            wait = min(120, 10 * (2 ** attempt), max(5, end - time.time() - 65))
            progress(f"Claude 응답 지연({code}) — {wait}초 뒤 다시 시도")
            time.sleep(wait)
            continue
        if re.search(r"credit balance|insufficient.?(credit|balance|fund)|billing", msg or "", re.I):
            raise RuntimeError(f"Claude(Anthropic API) 잔액 부족 — 충전 필요: console.anthropic.com → Plans & Billing에서 충전한 뒤 다시 시도하세요. (원문 {code}: {msg})")
        raise RuntimeError(f"Claude 호출 실패 {code}: {msg}")
    return claude_done(model, data, stage=stage, episode_id=episode_id, scene_no=scene_no, cut_code=cut_code, note=note)


def claude_headers():
    key = secrets("anthropic_api_key").get("anthropic_api_key")
    if not key:
        raise RuntimeError("Claude API 키가 없습니다. 대시보드 설정 → API 키에서 넣어 주세요")
    return {"x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"}


def claude_body(model, system, content, max_tokens):
    if isinstance(content, str):
        content = [{"type": "text", "text": content}]
    return {"model": model, "max_tokens": max_tokens,
            "system": [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            "messages": [{"role": "user", "content": content}]}


def claude_done(model, data, *, stage="other", episode_id=None, scene_no=None, cut_code=None, note=None, batch=False):
    """Claude 답 하나를 글로 바꾸고 비용을 기록한다(Batch로 받은 답은 반값)."""
    text = "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
    u = data.get("usage") or {}
    qty = {"input_tokens": u.get("input_tokens", 0), "output_tokens": u.get("output_tokens", 0),
           "cache_read_tokens": u.get("cache_read_input_tokens", 0), "cache_write_tokens": u.get("cache_creation_input_tokens", 0)}
    pin, pout = price("anthropic", model, "per_1m_input_tokens"), price("anthropic", model, "per_1m_output_tokens")
    usd = None
    if pin is not None and pout is not None:
        usd = round(((qty["input_tokens"] + qty["cache_write_tokens"] * CACHE_WRITE_X + qty["cache_read_tokens"] * CACHE_READ_X) * pin / 1e6
                     + qty["output_tokens"] * pout / 1e6) * (BATCH_X if batch else 1), 6)
    if batch:
        qty["batch"] = True
    cid = log_cost(stage, "anthropic", model, qty, usd=usd, episode_id=episode_id, scene_no=scene_no, cut_id=cut_code,
                   outcome="success", note=(f"{note} (Batch 반값)" if batch and note else note), job_id=(CURRENT.get("task") or {}).get("id"))
    CURRENT["last_stop"] = data.get("stop_reason")
    if data.get("stop_reason") == "max_tokens":
        log("주의: Claude 답이 길이 제한에 걸려 잘렸습니다")
    return text, cid


# ---------------- Claude Batch(대표 요청 2026-11-29): 긴 감독 설계는 Anthropic에 맡겨 두고(반값) 결과는 아무 컴퓨터나 받는다
# 요청과 결과는 Anthropic에 29일 보관된다 → 맡긴 컴퓨터가 꺼져도(인터넷이 끊겨도) 일은 계속 돌고, 항상 켜진 서버윈도우가 이어 받는다.
# 기다리는 동안 컴퓨터를 붙잡지 않는다: 맡긴 번호를 일(pipeline_tasks.payload)에 적고 1분 뒤 다시 확인하도록 대기열로 돌려놓는다.
BATCH_X = 0.5
BATCH_URL = "https://api.anthropic.com/v1/messages/batches"


def batch_submit(reqs):
    """reqs = [(custom_id, body)]. Batch 번호를 돌려준다."""
    code, d = http_json(BATCH_URL, claude_headers(), "POST",
                        {"requests": [{"custom_id": cid, "params": body} for cid, body in reqs]}, timeout=180)
    if code == 200 and isinstance(d, dict) and d.get("id"):
        return d["id"]
    msg = ((d or {}).get("error") or {}).get("message", "") if isinstance(d, dict) else str(d)[:200]
    if re.search(r"credit balance|insufficient.?(credit|balance|fund)|billing", msg or "", re.I):
        raise RuntimeError(f"Claude(Anthropic API) 잔액 부족 — 충전 필요: console.anthropic.com → Plans & Billing에서 충전한 뒤 다시 시도하세요. (원문 {code}: {msg})")
    raise RuntimeError(f"Claude Batch 맡기기 실패 {code}: {msg}")


def batch_status(bid):
    code, d = http_json(f"{BATCH_URL}/{bid}", claude_headers(), timeout=60)
    if code != 200 or not isinstance(d, dict):
        raise RuntimeError(f"Claude Batch 확인 실패 {code}: {str(d)[:200]}")
    return d


def batch_results(d):
    """끝난 Batch의 결과 {custom_id: result}. result = {"type": "succeeded", "message": {...}} 또는 errored·canceled·expired."""
    url = d.get("results_url") or f"{BATCH_URL}/{d['id']}/results"
    req = urllib.request.Request(url, headers=claude_headers())
    with urllib.request.urlopen(req, timeout=300) as r:
        raw = r.read().decode("utf-8", "replace")
    out = {}
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            x = json.loads(line)
        except ValueError:
            continue
        out[x.get("custom_id")] = x.get("result") or {}
    return out


def batch_error(res):
    """실패한 Batch 결과의 이유 한 줄(잔액 부족이면 바로 멈춤)."""
    e = res.get("error") or {}
    e = e.get("error") if isinstance(e.get("error"), dict) else e
    msg = f"{res.get('type')}: {(e or {}).get('type', '')} {(e or {}).get('message', '')}".strip()
    if re.search(r"credit balance|insufficient.?(credit|balance|fund)|billing", msg, re.I):
        raise RuntimeError(f"Claude(Anthropic API) 잔액 부족 — 충전 필요: console.anthropic.com → Plans & Billing에서 충전한 뒤 다시 시도하세요. (원문: {msg[:200]})")
    return msg


def batch_step(slot, reqs, label, wait=60):
    """이 일의 Claude 요청 묶음을 Batch로 맡기고, 끝났으면 결과 {custom_id: result}를 돌려준다.
    아직이면 Retry로 대기열에 돌려놓는다(컴퓨터를 붙잡지 않음, 다음 확인은 아무 컴퓨터나).
    맡긴 번호를 일에 적지 못하면(옛 DB) 이 컴퓨터가 끝까지 기다린다(다시 맡기면 비용이 두 번 드니까)."""
    t = CURRENT.get("task") or {}
    p = t.setdefault("payload", {}) if t else {}
    if p is None:
        p = t["payload"] = {}
    keys = [cid for cid, _ in reqs]
    bt = p.get(slot) if isinstance(p.get(slot), dict) else None
    saved = bool(bt and bt.get("id") and bt.get("keys") == keys)
    if not saved:
        bid = batch_submit(reqs)
        bt = {"id": bid, "keys": keys, "at": int(time.time())}
        saved = task_note({slot: bt})
        log(f"{label}: 요청 {len(keys)}개를 Anthropic Batch에 맡김({bid}, 반값)" + ("" if saved else " — 번호를 일에 적지 못해 이 컴퓨터가 끝까지 기다립니다"))
        if saved:
            raise Retry(wait, f"{label}: Anthropic에 맡김(Batch·반값) — 결과가 나오면 아무 컴퓨터나 이어 받습니다(이 컴퓨터가 꺼져도 계속 돎)")
    while True:
        try:
            d = batch_status(bt["id"])
        except Exception as ex:
            if saved:
                raise Retry(wait, f"{label}: Batch 확인이 잠시 안 됨({str(ex)[:60]}) — 1분 뒤 다시 확인")
            raise
        if d.get("processing_status") == "ended":
            return batch_results(d)
        rc = d.get("request_counts") or {}
        fin = sum(int(rc.get(k) or 0) for k in ("succeeded", "errored", "canceled", "expired"))
        mins = max(0, int((time.time() - (bt.get("at") or time.time())) / 60))
        msg = f"{label}: Anthropic Batch 처리 중 — {fin}/{len(keys)}개 끝남({mins}분째, 반값). 이 컴퓨터가 꺼져도 계속 돌고 아무 컴퓨터나 결과를 받습니다"
        if saved:
            raise Retry(wait, msg)
        progress(msg)
        time.sleep(30)


def pick_json(text, tag="json"):
    m = re.search(rf"<{tag}>\s*(.*?)\s*</{tag}>", text, re.S)
    raw = m.group(1) if m else text
    raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip())
    a, b = raw.find("{"), raw.rfind("}")
    if a < 0 or b < 0:
        raise RuntimeError("AI 답에서 결과(JSON)를 찾지 못했습니다")
    return json.loads(raw[a:b + 1])


def pick_tag(text, tag):
    m = re.search(rf"<{tag}>\s*(.*?)\s*</{tag}>", text, re.S)
    return m.group(1).strip() if m else None


def setting(ctx, key, sub, default=None):
    return ((ctx.get("settings") or {}).get(key) or {}).get(sub, default)


def bible_text(ctx, limit=60):
    """감독·감수자가 읽는 바이블. 영어 프롬프트(prompt_en)가 있으면 그 문장이 '고정 묘사'이고, 한국어 원문은 참고로만 붙인다."""
    rows = []
    for b in (ctx.get("bible") or [])[:limit]:
        en = (b.get("prompt_en") or "").strip()
        main = en or (b.get("description") or "")
        rows.append(f"- [{b.get('category')}] {b.get('name')}: {main}"
                    + (f" / 한국어 원문(참고): {b.get('description')}" if en and b.get("description") and b.get("description") != en else "")
                    + (f" / 고정 특징: {b.get('details')}" if b.get("details") else "")
                    + (f" / ★모습 단계: {b.get('same_as')}의 '{b.get('stage')}' 단계(같은 사람). 대본에 '{b.get('same_as')}({b.get('stage')})'로 적힌 컷은 이 항목의 얼굴·체형·머리·의상을 쓰고, 목소리·눈·팔찌 같은 공통 특징은 {b.get('same_as')} 항목을 따른다"
                       + ("" if b.get("images") else f" (이 단계 사진이 없으면 {b.get('same_as')}의 사진으로 얼굴만 참고)") if b.get("stage") and b.get("same_as") else "")
                    + (f" / 동일인: {b.get('same_as')}와 같은 사람(다른 시점·호칭). 이름·목소리·버릇·정체성은 이어지고, 외모는 이 항목 묘사를 따른다"
                       + ("" if b.get("images") else f", 이 항목 사진이 없으면 {b.get('same_as')}의 사진을 참고") if b.get("same_as") and not b.get("stage") else "")
                    + (f" / ★이 화에서는 '{b.get('variant')}' 모습으로 나온다(같은 사람): {b.get('change_note') or ''} — 묘사·사진·얼굴은 이 모습을 따른다" if b.get("variant") else "")
                    + (f" / 변화: {b.get('change_note')}" if b.get("change_note") and not b.get("variant") else "")
                    + (f" / 나오는 화: {', '.join(map(str, b.get('apply_eps')))}화" if b.get("apply_eps") else "")
                    + (" (사진 있음)" if b.get("images") else
                       f" (사진 있음: 앞서 연출된 장면 사진 {len(b.get('refs'))}장 — references에 넣으면 앞 화와 같은 공간으로 이어짐)" if b.get("refs")
                       else " (사진 없음: 묘사로)" if b.get("category") in ("location", "background", "prop") else ""))
    return "\n".join(rows) or "(바이블이 비어 있음)"


def bible_entry(ctx, name):
    """이름으로 바이블 항목 찾기. 감독이 '린(과거)'처럼 괄호를 붙여도 '린'을 찾는다."""
    if not name:
        return None
    bl = ctx.get("bible") or []
    for b in bl:
        if b.get("name") == name:
            return b
    base = re.sub(r"\s*[\(\[].*?[\)\]]\s*", "", name).strip()
    for b in bl:
        if re.sub(r"\s*[\(\[].*?[\)\]]\s*", "", b.get("name") or "").strip() == base:
            return b
    return None


def lessons_text(ctx, limit=30, role=None):
    """교훈(지난 감수에서 배운 것). role이 있으면 그 사람에게 준 교훈만(받는 사람이 비어 있으면 감독용)."""
    ls = ctx.get("lessons") or []
    if role:
        ls = [l for l in ls if role in (l.get("targets") or []) or (role == "감독" and not l.get("targets"))]
    rows = [f"- ({l.get('category')}) {l.get('rule')}" + (f"  · 실패 예: {l.get('bad_example')}" if l.get("bad_example") else "")
            for l in ls[:limit]]
    return "\n".join(rows) or "(아직 없음)"


def role_lessons_block(ctx, role, title=None):
    """감수자들이 이 사람에게 준 피드백(교훈)을 프롬프트 앞부분에 넣을 블록. 없으면 빈칸."""
    t = lessons_text(ctx, 20, role)
    return "" if t == "(아직 없음)" else f"\n\n[{title or role + '에게 온 감수자 피드백'} — 지난 제작에서 배운 것, 먼저 적용]\n{t}\n"


def series_lessons(series_id):
    try:
        return {"lessons": rpc("agent_get_lessons", p_token=TOKEN, p_series=series_id, p_include_candidates=False) or []}
    except Exception:
        return {"lessons": []}


def continuity_text(ctx):
    rows = [f"- {x.get('name')}: {x.get('state')}" + (f" (씬 {x['scene_no']})" if x.get("scene_no") else "") for x in (ctx.get("prev_continuity") or [])]
    return "\n".join(rows) or "(첫 화이거나 기록 없음)"


def notes_text(ctx):
    rows = [f"- {('씬 ' + str(n['scene_no'])) if n.get('scene_no') else '화 전체'} [{'필수' if n.get('priority') == 'must' else '참고'}"
            f"{' · 중요 장면' if n.get('important') else ''}] {n.get('content')}" for n in (ctx.get("notes") or [])]
    return "\n".join(rows) or "(없음)"


def guide(ctx, *names):
    g = ctx.get("guidelines") or {}
    return "\n\n".join(f"[{n} 지침]\n{g[n]}" for n in names if g.get(n))


# ---------------- 작가실
DIALOG_LINE = re.compile(r"^\s*([^\s:()（）\[\]]{1,14})\s*[:：]\s*(.+)$")
# "이름: 내용" 모양이지만 대사가 아닌 설명 줄의 머리(대표 지적 12/10: 화면·액션·장르·자막 줄을 대사로 세어 다듬기가 '대사 보존 46%'로 실패)
NOT_SPEAKER = re.compile(r"^(?:캐릭터|인물|위치|시선|손\s*[·・]|감정\s*[·・]|구도|무빙|행동|연속성|장소|시간|등장|배경|지문|카메라|소품|의상|효과|컷|씬|참고|메모|노트"
                         r"|화면|액션|자막|장르|러닝타임|분위기|시점|연출|상황|설명|영상|스타일|전체|주요|제목|타이틀|로그라인|줄거리|시놉시스|기획|음악|사운드|조명|색감|비율"
                         r"|전환|트랜지션|인서트|오프닝|엔딩|다음\s*화|예고|외형|특징|설정"
                         r"|(?:SFX|BGM|CUT|SCENE|EPISODE|NOTE|TIP|INT|EXT|FX|VFX|CG)(?![A-Za-z]))", re.I)


def dialog_set(text):
    """대사 줄(이름: 대사)에서 괄호 지시를 뺀 대사만 모은다(나누기 전후 대사가 그대로인지 확인용)."""
    out = []
    for ln in (text or "").splitlines():
        m = DIALOG_LINE.match(ln)
        if m and not m.group(1).startswith("S#") and not NOT_SPEAKER.match(m.group(1)):
            out.append(re.sub(r"\s+", "", re.sub(r"[（(][^)）]*[)）]", "", m.group(2))))
    return [x for x in out if x]


def writers_split(t, p):
    """감독이 컷으로 설계하지 못한 긴 씬을 작가실이 대사·사건·감정선 그대로 2~3개 부분(S#7-1, S#7-2)으로 나눈다."""
    ep = t["episode_id"]
    ctx = rpc("agent_context", p_token=TOKEN, p_episode=ep, p_version=p.get("source_version_id"))
    src = ctx.get("script")
    if not src or not src.get("content"):
        raise RuntimeError("작가실이 고칠 확정 대본이 없습니다")
    e = ctx.get("episode") or {}
    epno = int(e.get("number") or 0)
    model = setting(ctx, "generation", "claude_writer", "claude-opus-5-5")
    all_sc = split_scenes(src["content"])
    targets = [int(x) for x in p.get("scenes") or []]
    if 0 in targets:   # 예전 버전이 '화 전체(S#0)를 나눠 달라'고 남긴 요청: 이제 씬 구분을 알아보므로 나눌 필요 없이 감독이 씬별로 다시 설계
        real = [s for s, _, _ in all_sc if s > 0]
        if not real:
            raise RuntimeError(f"{epno}화 확정 대본에 씬 구분이 없어 화 전체가 씬 하나로 읽혔습니다. 이렇게 하세요: 대본 탭에서 씬마다 '00:12–00:48 | 장소' 줄을 넣고 확정하세요")
        rpc("agent_add_task", p_token=TOKEN, p={"kind": "director", "episode_id": ep, "payload": {"script_version_id": src["id"]}})
        return f"{epno}화는 이제 씬 {len(real)}개로 읽힙니다(대본의 '시간 | 장소' 줄). 화 전체를 나눌 필요 없이 감독이 씬별로 다시 설계합니다"
    prep = bool(p.get("prep"))   # 컷 설계 전 제작용 나누기(작가실이 먼저 끝내고 감독은 나누기를 요청하지 않음)
    why_line = (f"컷 설계 전에 제작용으로 씬을 나눈다. 한 부분은 {SCENE_MAX_SEC}초 이하(영상 컷 15초 2개 이내)가 되게 한다."
                if prep else "감독이 아래 씬을 영상 컷으로 설계하지 못했다(씬이 너무 길어 한 번에 설계할 수 없음).")
    system = (guide(ctx, "작가실") or "너는 드라마 작가실이다.") + role_lessons_block(ctx, "작가실") + f"""

[이번 일 — 제작용 씬 나누기]
{why_line} 이 씬을 자연스러운 전환점(장소·시간이 바뀌는 곳 우선)에서 2~4개 부분으로 나눈다.""" + """
- 절대 바꾸지 않는 것: 대사(한 글자도), 사건 순서, 감정선, 등장인물, 복선. 새 대사·새 사건을 만들지 않는다.
- 나누는 곳: 장소·시간이 바뀌는 곳, 감정이 크게 꺾이는 곳, 인물이 들고 나는 곳, 긴 침묵·행동 전환.
- 원고가 컷 블록(CUT 줄 + 캐릭터·행동·대사 줄)으로 되어 있으면 블록 첫 줄(CUT 줄) 앞에서만 나눈다. 블록 중간에 부분 머리를 넣지 않는다(1화: 컷 중간에 머리가 끼어 감독이 없는 컷을 지어냄).
- 반복되는 지문·늘어지는 동작 묘사는 짧게 다듬어도 된다(뜻은 그대로).
- 각 부분 머리: "S#{번호}-{1,2,3} | 시간 구간 | 장소 | 낮·밤 / 등장: 인물". 번호는 원래 씬 번호 그대로(예: S#7-1, S#7-2). 시간 구간은 원래 구간을 나눠서.
답 형식: <scene>나눈 씬 전체(부분 머리 포함)</scene> 다음에 <json>{"cut_points": ["어디서 왜 나눴는지(한국어)"], "trimmed": ["다듬은 지문(있으면)"]}</json>"""
    new_body, notes, orig_of = {}, [], {}

    def split_one(n):
        orig = next((b for sn, _, b in all_sc if sn == n), None)
        if not orig:
            notes.append(f"S#{n}: 대본에서 찾지 못함")
            return
        orig_of[n] = orig   # 이미 나뉜 씬(S#7-1·7-2)이면 그중 이 부분만 바꾼다(다른 부분을 덮어써 대사가 사라지던 문제)
        kept = 0
        for attempt in range(2):
            progress(f"작가실이 {'컷 설계 전에' if prep else '감독 요청으로'} {epno}화 S#{n}을(를) 나누는 중{' (다시)' if attempt else ''}")
            text, _ = claude(model, system, f"{epno}화 「{e.get('title') or ''}」\n[감독 피드백]\n{p.get('why') or ''}\n" + "\n".join(p.get("detail") or [])
                             + (f"\n[대표 요청]\n{p.get('note')}" if p.get("note") else "")
                             + f"\n\n[나눌 씬]\n{orig}" + ("\n\n[중요] 지난번 답에서 대사가 바뀌거나 빠졌다. 대사는 한 글자도 바꾸지 말 것." if attempt else ""),
                             max_tokens=12000, stage="script_revision", episode_id=ep, note=f"작가실: 긴 씬 나누기 S#{n}")
            body = pick_tag(text, "scene") or ""
            heads = re.findall(rf"S\s*#\s*{n}\s*-\s*\d+", body)
            want, got = dialog_set(orig), dialog_set(body)
            kept = sum(1 for x in want if x in got) / max(1, len(want))
            if len(heads) >= 2 and kept >= 0.95:
                new_body[n] = body.strip()
                cp = safe_json(text).get("cut_points") or []
                notes.append(f"S#{n} → {len(heads)}개 부분으로 나눔" + (f" ({'; '.join(map(str, cp[:3]))})" if cp else ""))
                break
        else:   # AI가 대사를 지키지 못하면 원문을 줄 단위로 기계적으로 나눈다(글자 하나 안 바뀜)
            body = mech_split(n, orig)
            if body:
                new_body[n] = body
                notes.append(f"S#{n} → {len(re.findall(rf'S#{n}-\d+', body))}개 부분으로 나눔(원문 그대로 줄 단위로 나눔 · AI 나누기는 대사 보존 {int(kept * 100)}%라 쓰지 않음)")
            else:
                notes.append(f"S#{n}: 너무 짧아 나누지 않음")

    for r in parallel([(lambda n=n: split_one(n)) for n in targets], workers=3):   # 여러 씬을 동시에
        if isinstance(r, Exception):
            notes.append(f"나누기 실패: {str(r)[:120]}")
    if not new_body:   # 나눌 게 없어도 제작은 멈추지 않는다: 감독이 그 씬을 그대로(컷 여러 개로) 설계
        pl = {"script_version_id": src["id"], "prepped": True}
        if not prep and targets:
            pl.update({"scenes": [x for x in targets if x > 0], "retry_scenes": True})
        rpc("agent_add_task", p_token=TOKEN, p={"kind": "director", "episode_id": ep, "payload": pl})
        return f"나눌 씬이 없어 그대로 둡니다({' / '.join(notes)}) · 감독이 이어서 컷을 설계합니다"
    content = normalize_scene_heads(src["content"])   # 나눈 씬 본문과 같은 모양(S# 머리 붙인 대본)에서 바꿔 넣는다
    for sn, body in new_body.items():
        content = content.replace(orig_of[sn], body, 1)
    content = normalize_scene_heads(content)   # S#3-1·3-2 → S#3·S#4…: 씬 번호를 화 처음부터 순서대로
    note = f"작가실: 제작용 씬 나누기(대사 그대로) — " + " / ".join(notes)
    vid = rpc("agent_save_script_draft", p_token=TOKEN, p_episode=ep, p_content=content, p_note=note[:480])
    # 컷 설계 전 나누기면 화 전체, 예전 감독 요청이면 나눈 씬부터 끝까지(번호가 한 칸씩 밀림) 다시 설계
    follow = {"prepped": True} if prep else {"scenes": [s for s, _, _ in split_scenes(content) if s >= min(new_body)], "prepped": True, "retry_scenes": True}
    rpc("agent_set_script_followup", p_token=TOKEN, p_id=vid, p={"kind": "director", "payload": follow})
    # 대사·사건은 그대로(AI 나누기는 95% 이상 확인, 아니면 원문 줄 단위)라 대표 확정 없이 바로 확정
    try:
        rpc("agent_confirm_split", p_token=TOKEN, p_id=vid, p_summary=note[:480])
    except Exception as ex:   # DB 반영 전이면 예전 방식(정리본 자동 확정 설정)으로
        log(f"씬 나누기 확정 실패, 일반 확정 시도: {ex}")
        try:
            rpc("agent_confirm_script", p_token=TOKEN, p_id=vid, p_summary=note[:480])
        except Exception:
            notify(f"{epno}화 씬 나누기 정리본: 확정을 기다립니다", note[:300] + "\n대사는 그대로입니다. 대본 탭에서 확정하면 감독이 컷을 설계합니다.")
            return note + " · 확정 대기"
    return note + " · 자동 확정 → 감독이 컷 설계"


def _dnorm(s):
    return re.sub(r"[^0-9A-Za-z가-힣]", "", s or "")


def dlg_kept(orig, new):
    """원고의 대사가 정리본에 글자 그대로 남았는가(화자 표기·줄 모양이 바뀌어도). (보존 비율, 빠진 대사 목록)"""
    body = _dnorm(new)
    want = []
    for ln in (orig or "").splitlines():
        m = DIALOG_LINE.match(ln)
        if not m:
            continue
        name, t = m.group(1), m.group(2)
        if NOT_SPEAKER.match(name):
            continue
        if re.match(r"^(대사|음향)", name):   # "대사/음향: 탄: 너 정말…" → "너 정말…", "대사/음향: 대사 없음" → 건너뜀
            m2 = re.match(r"^\s*([^:：]{1,16}?)\s*[:：]\s*(.+)$", t)
            if not m2:
                continue
            t = m2.group(2)
        t = re.sub(r"[（(][^)）]*[)）]", "", t).strip()
        if len(_dnorm(t)) < 2 or re.match(r"^(대사\s*없음|없음|현장음)", t):
            continue
        want.append(t)
    lost = [w for w in want if _dnorm(w) not in body]
    return (1 - len(lost) / max(1, len(want))), lost


def dlg_texts(text):
    """대사 글자만(화자 이름은 빼고, 이름에 띄어쓰기가 있어도) — 바이블 반영 때 화자 이름만 바뀌었는지 확인용."""
    out = []
    for ln in (text or "").splitlines():
        s = ln.strip()
        if not s or re.match(r"^[*#>\[\s]*S\s*#", s) or re.match(r"^\d{1,2}:\d{2}", s):
            continue
        m = re.match(r"^([^:：()（）\[\]]{1,20})[:：]\s*(.+)$", s)
        if m and not re.match(r"^(등장|장소|시간|배경)\s*$", m.group(1).strip()):
            out.append(re.sub(r"\s+", "", re.sub(r"[（(][^)）]*[)）]", "", m.group(2))))
    return [x for x in out if x]


def writers_bible_sync(t, p):
    """시리즈 바이블에 새로 넣거나 바꾼 항목(예: '예뻐진 린')을 대본에 반영한다. 대사 내용·사건·순서는 그대로,
    씬 머리 '등장', 대사 화자 이름, 지문의 인물·장소 표기만 바이블대로. 바뀐 씬만 받아 바꿔 끼우고, 대표가 대본 탭에서 확정한다."""
    ep = t["episode_id"]
    ctx = rpc("agent_context", p_token=TOKEN, p_episode=ep)
    src = ctx.get("script") or ctx.get("latest_draft")
    if not src or not src.get("content"):
        raise RuntimeError("반영할 대본이 없습니다. 대본 탭에서 원고를 넣고 확정해 주세요")
    e = ctx.get("episode") or {}
    epno = int(e.get("number") or 0)
    names = [x for x in (p.get("names") or []) if x]
    bible = ctx.get("bible") or []
    focus = [b for b in bible if not names or b.get("name") in names]
    if not focus:   # 고른 항목이 이 화에는 나오지 않음(예: 8화부터 나오는 '예뻐진 린'을 1화에) → 바꿀 것 없음
        return f"{epno}화: 고른 항목({', '.join(names)})은 이 화에 나오지 않아 바꿀 곳이 없습니다(바이블 '나오는 화' 기준)"
    model = setting(ctx, "generation", "claude_writer", "claude-opus-5-5")
    content = normalize_scene_heads(src["content"])
    scenes = split_scenes(content)
    system = (guide(ctx, "작가실") or "너는 드라마 작가실이다.") + role_lessons_block(ctx, "작가실") + f"""

[이번 일 — 시리즈 바이블을 대본에 반영]
대표가 시리즈 바이블에 아래 항목을 새로 넣거나 바꿨다. 대본이 바이블과 맞게 표기를 고친다.
- 고치는 것: 씬 머리의 '등장:' 인물, 대사 화자 이름, 지문 속 인물·장소·소품 이름과 모습 묘사(바이블 항목 이름 그대로).
- 같은 사람의 다른 모습(동일인 항목, 예: 변신 후 '예뻐진 린')은 대본 흐름상 그 모습이 된 순간부터 그 이름으로 쓴다. 그 전 씬은 원래 이름 그대로.
- 단, '★모습 단계' 항목(예: 린 A1)은 이름을 바꾸지 않는다 — 대사 화자·등장은 원래 이름(린) 그대로 두고, 단계는 '린(A1)'처럼 괄호 표기로만 남긴다(이미 있으면 그대로).
  언제부터인지는 대본의 사건(변신·시간 경과 등)과 바이블의 변화 설명·나오는 화를 근거로 정하고, reason에 적는다.
- 절대 바꾸지 않는 것: 대사 내용(글자 그대로), 사건, 순서, 씬 구분과 번호, 감정선. 새 대사·새 사건을 만들지 않는다.
- 바꿀 게 없는 씬은 답에 넣지 않는다.

[시리즈 바이블 — 이름은 반드시 이대로]
{bible_text(ctx)}

[이번에 반영할 항목]
""" + "\n".join(f"- [{b.get('category')}] {b.get('name')}: {(b.get('description') or b.get('prompt_en') or '')[:300]}"
              + (f" / 동일인: {b.get('same_as')}" if b.get("same_as") else "") + (f" / 변화: {b.get('change_note')}" if b.get("change_note") else "")
              + (f" / 나오는 화: {b.get('apply_eps')}" if b.get("apply_eps") else "") for b in focus) + """

답 형식: 바뀐 씬마다 <scene no="번호">씬 전체(머리 포함, 고친 뒤)</scene> 를 차례로, 맨 끝에
<json>{"changes": [{"scene_no": 3, "what": "무엇을 바꿨나", "reason": "왜(대본 근거)"}], "summary": "대표용 두세 줄"}</json>"""
    user = f"{epno}화 「{e.get('title') or ''}」" + (f"\n[대표 메모]\n{p.get('note')}" if p.get("note") else "") + f"\n\n[대본]\n{content}"
    progress(f"작가실이 {epno}화 대본에 바이블({', '.join(b.get('name') for b in focus[:6])})을 반영하는 중")
    text, _ = claude(model, system, user, max_tokens=32000, stage="script_revision", episode_id=ep, note="작가실: 바이블 반영")
    got = {int(m.group(1)): m.group(2).strip() for m in re.finditer(r'<scene\s+no="?(\d+)"?\s*>(.*?)</scene>', text or "", re.S)}
    meta = safe_json(text)
    body_of = {n: b for n, _, b in scenes}
    applied, skipped = [], []
    new = content
    for n, body in got.items():
        old = body_of.get(n)
        if not old:
            skipped.append(f"S#{n}(대본에 없음)")
            continue
        # 대사 글자는 그대로여야 한다(화자 이름만 바뀌는 것은 허용)
        if dlg_texts(old) != dlg_texts(body):
            skipped.append(f"S#{n}(대사가 바뀌어 반영 안 함)")
            continue
        new = new.replace(old, body, 1)
        applied.append(n)
    if not applied:
        summary = (meta.get("summary") or "") or "바꿀 곳이 없었습니다"
        notify(f"{epno}화 바이블 반영: 바꿀 곳 없음", (summary + (" · 건너뜀: " + ", ".join(skipped) if skipped else ""))[:300])
        return f"{epno}화: 바이블과 이미 맞아 바꿀 곳이 없습니다" + (f" (건너뜀: {', '.join(skipped)})" if skipped else "")
    ch = meta.get("changes") or []
    note = (f"작가실: 바이블 반영({', '.join(b.get('name') for b in focus[:5])}) — S#{', S#'.join(map(str, sorted(applied)))} · "
            + "; ".join(f"S#{c.get('scene_no')} {c.get('what')}" for c in ch[:6]))[:480]
    rpc("agent_save_script_draft", p_token=TOKEN, p_episode=ep, p_content=new, p_note=note)
    notify(f"{epno}화 바이블 반영 정리본: 확정을 기다립니다",
           ((meta.get("summary") or note) + (" · 건너뜀: " + ", ".join(skipped) if skipped else "") + "\n대사는 그대로입니다. 대본 탭에서 비교하고 확정하세요.")[:400])
    return note + (f" · 건너뜀 {', '.join(skipped)}" if skipped else "") + " · 대본 탭에서 확정 대기"


@task("writers_room")
def t_writers_room(t):
    ep = t["episode_id"]
    p = t.get("payload") or {}
    if p.get("mode") == "split_scenes":
        return writers_split(t, p)
    if p.get("mode") == "bible_sync":
        return writers_bible_sync(t, p)
    ctx = rpc("agent_context", p_token=TOKEN, p_episode=ep, p_version=p.get("source_version_id"))
    src = (ctx.get("script") if p.get("source_version_id") else None) or ctx.get("latest_draft") or ctx.get("script")
    if not src or not src.get("content"):
        raise RuntimeError("작가실이 읽을 원고가 없습니다. 대본 탭에서 원고를 넣어 주세요")
    wr = rpc("agent_writers_room_context", p_token=TOKEN, p_episode=ep) or {}
    if p.get("fix_issues") and not p.get("original"):   # 대본 감수 반영: 빠진 것을 되살리려면 대표 원고가 필요
        vers = rpc("agent_script_versions", p_token=TOKEN, p_episode=ep) or []
        p["original"] = (next((v for v in vers if (v.get("note") or "").startswith("원고") or v.get("version_no") is None), {}) or {}).get("content") or ""
        progress(f"작가실이 대본 감수에서 나온 {len(p['fix_issues'])}건을 그대로 반영하는 중")
    model = setting(ctx, "generation", "claude_writer", "claude-opus-5-5")
    e = ctx.get("episode") or {}
    system = role_lessons_block(ctx, "작가실").lstrip() + (guide(ctx, "작가실") or "너는 드라마 작가실이다. 흐름은 그대로 두고 감정선과 감정 연결 장치만 다듬는다.") + f"""

[시리즈 바이블 — 인물·장소 이름은 반드시 이대로]
{bible_text(ctx)}

[답 형식 — 반드시 지킨다]
<draft>
(제작용 정리본 전체. 원고의 모든 씬을 순서대로. 씬 머리 형식: S#번호 | 시간 구간 | 장소 | 낮·밤 / 등장: 인물)
</draft>

[영상용 정리 — 대본이 어떤 모양으로 와도 작가실이 '찍을 수 있는 대본'으로 만든다(대표 결정 11/30)]
- 대사는 한 글자도 바꾸지 않는다(화자·대사 줄을 원고 그대로 옮긴다). 사건 순서·감정선·씬 순서도 그대로.
- 행동은 비트로 쪼갠다: 한 줄에 동작이 여러 개 묶였으면 순서대로 나눈다.
  예) "심사위원이 서류를 넘기며 말한다" → "행동: ① 서류를 내려다본다 ② (말하며) 왼손으로 한 장을 넘긴다 — 오른손은 펜을 쥔 채 탁자 위 ③ 눈만 들어 린을 본다"
- 손·소품 상태를 적는다: 누가 무엇을 어느 손에 들고 있는지, 언제 내려놓는지(씬 안에서 앞뒤가 이어지게).
- 위치·시선을 적는다: 인물이 어디에(앉음·섬, 문 쪽·창가), 누구를 보는지. 같은 씬에서 좌우가 바뀌지 않게.
- 할 수 없는 동작을 고친다: 한 손으로 두 가지 일, 같은 순간에 두 동작 → 순서대로 나눈다. 고친 곳은 changes에 적는다.
- 원고에 "0~1초 준비 … 마지막 1초 반응 유지" 같은 기계적 시간 템플릿이 있으면 실제로 보이는 행동 비트로 바꾼다(씬·컷 시간 구간은 그대로).
- 원고에 컷·구도 지시(CUT 줄, 구도/무빙)가 있으면 지우지 말고 그대로 둔다(감독이 참고). 구도 지시는 바꾸지 않는다.
- 한 씬 안에서 장소가 바뀌는 비트(예: 오디션장 안 → 복도)는 새 씬으로 나눈다.

[제작용 씬 나누기 — 감독이 바로 컷 설계를 할 수 있게, 작가실이 여기서 끝낸다]
- 씬은 장소(배경)별로 구분한다: 장소나 시간이 바뀌면 새 씬이다. 한 씬 안에 장소가 둘이면 둘로 나눈다. 씬 머리의 장소 이름은 바이블 장소 이름을 그대로 쓴다.
- 한 씬은 {SCENE_MAX_SEC}초 이하. 넘으면 감정이 꺾이는 곳·인물이 들고 나는 곳에서 나눈다(대사 한 줄을 중간에 끊지 않는다). 시간 구간도 나눠 적는다.
- 씬 번호는 화 처음부터 S#1, S#2, S#3…으로 순서대로. 'S#2-1' 같은 가지 번호는 쓰지 않는다.
- 나누기만 하는 곳에서는 대사·사건·순서를 바꾸지 않는다.
<json>
{{"emotion_curve": "시작 감정 → 전환점 → 끝 감정",
  "changes": [{{"scene_no": 1, "before": "원문 일부", "after": "바꾼 것", "reason": "감정선 근거"}}],
  "proposals": [{{"scene_no": 1, "kind": "add_scene|remove_scene|reorder|event_timing|reveal|relationship|setting|ending|other",
                 "current_text": "", "proposed_text": "", "reason": "", "impact": ""}}],
  "summary": "대표용 변경 요약 3~5줄"}}
</json>"""
    approved = wr.get("approved") or []
    ppl = [n for n in (ctx.get("notes") or []) if "PPL" in (n.get("content") or "")]
    if ppl:
        system += """

[PPL·협찬 반영 — 가장 중요]
대표 연출 메모에 'PPL 강조 노출'이 있는 씬은 그 장소·소품이 화면에서 세게 보이도록 지문(행동·배치·카메라)으로 넣는다.
- 흐름이 절대 흐트러지면 안 된다: 사건 순서, 감정선, 대사의 뜻, 복선·반전, 씬 순서는 그대로. 새 대사·새 사건을 만들지 않는다(꼭 필요하면 대사 없는 행동으로).
- 늘어난 화면 시간만큼 같은 씬이나 앞뒤 씬의 군더더기(반복 지문, 늘어지는 동작, 같은 뜻의 대사 꼬리)를 축약해서 씬 시간 구간과 화 전체 길이를 원래대로 맞춘다.
- 광고처럼 보이는 설명 대사·상표 이름 언급은 하지 않는다. 인물이 자연스럽게 쓰는 순간에 카메라가 가까이 머문다.
- changes에 PPL을 넣은 곳과 축약한 곳을 각각 적는다(reason에 'PPL 반영' 또는 'PPL 시간 확보를 위한 축약')."""
    user = f"""{e.get('number')}화 「{e.get('title') or ''}」 원고를 정리해 주세요.

[대표 연출 메모]
{notes_text(ctx)}

[앞뒤 화 발췌]
{json.dumps(ctx.get('neighbors') or [], ensure_ascii=False)[:3000]}

{('[대본감수자 지적 — 대표가 그대로 적용하라고 함. 아래를 모두 고친다(빠진 씬·대사는 원고에서 그대로 되살리고, 순서·번호·장소 구분을 바로잡는다)]' + chr(10) + json.dumps(p.get('fix_issues'), ensure_ascii=False)[:8000] + chr(10) + '[대표 원고(빠진 것 되살리기용)]' + chr(10) + (p.get('original') or '')[:40000] + chr(10) + chr(10)) if p.get('fix_issues') else ''}[대표가 승인한 흐름 변경 — 이번 정리본에 반영]
{json.dumps([{**{k: a.get(k) for k in ('scene_no', 'kind', 'proposed_text', 'reason')}, **({'대표_결정': a['owner_note']} if a.get('owner_note') else {})} for a in approved], ensure_ascii=False) if approved else '(없음)'}

[원고]
{src['content']}"""
    progress(f"작가실이 {e.get('number')}화 원고를 읽고 감정선을 정리하는 중")
    text, _ = claude(model, system, user, max_tokens=32000, stage="script_revision", episode_id=ep, note="작가실 정리본")
    script = pick_tag(text, "draft")
    # 긴 화는 답이 길이 제한에 걸려 정리본이 중간에 잘린다 → 마지막 완성된 씬까지 살리고 그 뒤를 이어서 쓰게 한다(최대 3번)
    for k in range(3):
        if script or "<draft>" not in text:
            break
        part = text.split("<draft>", 1)[1]
        heads = list(SCENE_HEAD.finditer(part))
        if len(heads) < 2:
            break
        keep = part[:heads[-1].start()].rstrip()          # 잘린 마지막 씬은 버림
        last_no = int(heads[-2].group(1))
        progress(f"작가실 정리본이 길어 이어서 쓰는 중({k + 1}) — S#{last_no + 1}부터")
        cont, _ = claude(model, system, user + f"""

[이어서 쓰기] 정리본이 길어 S#{last_no}까지만 썼다. 아래는 지금까지 쓴 정리본의 끝부분이다. 원고에서 그 다음 내용부터 끝까지 같은 규칙으로 이어서,
씬 번호는 S#{last_no + 1}부터 이어 붙여 <draft>…</draft>에 넣는다(앞부분을 다시 쓰지 않는다). JSON은 마지막에 한 번만.
[지금까지 쓴 끝부분]
{keep[-2500:]}""", max_tokens=32000, stage="script_revision", episode_id=ep, note=f"작가실 정리본(이어서 {k + 1})")
        more = pick_tag(cont, "draft") or (cont.split("<draft>", 1)[1] if "<draft>" in cont else "")
        text = "<draft>\n" + keep + "\n\n" + more.strip() + ("\n</draft>" if pick_tag(cont, "draft") else "") + "\n" + cont.split("</draft>", 1)[-1]
        script = pick_tag(text, "draft")
    meta = safe_json(text)
    if not script or len(script) < len(src["content"]) * 0.5:
        raise RuntimeError("정리본이 원고보다 너무 짧게 나왔습니다(잘림 의심). 다시 시도해 주세요")
    kept, lost = dlg_kept(src["content"], script)
    if kept < 0.97:   # 대사가 바뀌거나 빠졌으면 한 번 더(빠진 대사를 짚어 준다)
        progress(f"작가실 정리본 대사 보존 {int(kept * 100)}% → 빠진 대사 {len(lost)}줄을 짚어 다시 정리하는 중")
        text2, _ = claude(model, system, user + "\n\n[중요] 지난 정리본에서 아래 대사가 빠지거나 바뀌었다. 대사는 원고 글자 그대로 모두 넣는다:\n" + "\n".join(lost[:40]),
                          max_tokens=32000, stage="script_revision", episode_id=ep, note="작가실 정리본(대사 보존 다시)")
        s2 = pick_tag(text2, "draft")
        if s2 and dlg_kept(src["content"], s2)[0] > kept:
            script, text, meta = s2, text2, safe_json(text2)
            kept, lost = dlg_kept(src["content"], script)
    if kept < 0.9:
        raise RuntimeError(f"작가실 정리본에서 대사가 {len(lost)}줄 빠지거나 바뀌었습니다(보존 {int(kept * 100)}%) — 예: " + " / ".join(lost[:3]))
    vid = rpc("agent_save_script_draft", p_token=TOKEN, p_episode=ep, p_content=script,
              p_note=f"작가실 정리본 · 감정 곡선: {meta.get('emotion_curve', '')}"[:480])
    n_pace = 0
    if not p.get("fix_issues"):
        try:
            new, n_pace, est = pacing_pass(ctx, ep, script, vid, bool(p.get("auto_run")))
            if p.get("auto_run") and n_pace and new.strip() != script.strip():
                vid = rpc("agent_save_script_draft", p_token=TOKEN, p_episode=ep, p_content=new,
                          p_note=f"늘어짐 주의 {n_pace}곳 자동 반영 · 목표 {target_secs(ctx)}초"[:480])
                script = new
        except Exception as ex:
            log(f"늘어짐 주의 실패(정리본은 그대로): {ex}")
            n_pace = 0
    props = [x for x in (meta.get("proposals") or []) if x.get("proposed_text")]
    for x in props:
        rpc("agent_add_story_proposal", p_token=TOKEN, p={**x, "episode_id": ep, "script_version_id": vid})
    if approved:
        rpc("agent_mark_proposal_applied", p_token=TOKEN, p_ids=[a["id"] for a in approved])
    changes = meta.get("changes") or []
    summary = (meta.get("summary") or "") + f"\n변경 {len(changes)}곳" + (f" · 흐름 변경 제안 {len(props)}건(대표 승인 필요)" if props else "") \
        + (f" · 늘어짐 주의 {n_pace}곳({'자동 반영' if p.get('auto_run') else '대본 탭에서 반영/그대로'})" if n_pace else "")
    confirmed = None
    if p.get("fix_issues"):   # 대본 감수 결과를 대표가 '그대로 적용'으로 맡긴 것 → 바로 확정(→ 감독이 컷 설계를 다시). 흐름 변경 제안은 정리본에 안 들어가고 따로 대표 결정을 기다린다
        confirmed = rpc("agent_confirm_script", p_token=TOKEN, p_id=vid, p_summary="대본 감수 반영: " + summary[:300])
    elif wr.get("auto_confirm") is True and not props and not ppl:   # PPL을 넣고 축약한 수정본은 늘 대표가 읽고 확정
        confirmed = rpc("agent_confirm_script", p_token=TOKEN, p_id=vid, p_summary=summary)   # 확정되면 DB가 감독 컷 설계를 바로 맡긴다
    else:
        notify(f"{e.get('number')}화 작가실 {'PPL 반영 수정본' if ppl else '정리본'} 도착", summary[:300] + "\n대본 탭(또는 지시 탭)에서 확정하면 감독이 바로 컷 설계를 시작합니다", "warning" if props or ppl else "info")
    return f"정리본 저장" + (f", v{confirmed}로 확정 → 감독 컷 설계 시작" if confirmed else ", 확정 대기") + f" · 변경 {len(changes)}곳 · 제안 {len(props)}건" + (f" · 늘어짐 주의 {n_pace}곳" if n_pace else "")


# ---------------- 감독 + 감정감수자
CUT_SCHEMA = """{"scene_no": 1, "cut_no": 1, "code": "E01-S01-C01", "scene_heading": "S#1 | 00:00–00:12 | 장소 | 낮",
 "seconds": 10, "summary": "이 컷에서 일어나는 일", "dialogue": "린: (떨리며, 점점 높아지며) 대사 그대로",
 "emotion": "감정선", "expression_beats": [{"t": "0-3", "who": "린", "face": "놀람 → 입술을 깨묾"}, {"t": "3-5", "who": "린", "face": "…"}],
 "camera": "샷·앵글·움직임", "reference_names": ["린", "연습실"],
 "staging": {"composition": "구도: 샷 크기·카메라 높이·인물 배치(예: 바스트샷, 눈높이, 린 화면 왼쪽 1/3·탄 오른쪽)",
             "lighting": "조명: 빛이 어디서 어떻게(예: 오른쪽 창에서 늦은 오후 햇빛이 비스듬히, 얼굴 왼쪽은 그늘)",
             "blocking": "연출: 인물 동선·움직임 방향(예: 린이 화면 왼쪽에서 오른쪽으로 걸어 들어와 탄 앞에 멈춤)",
             "connect": "다음 컷으로 이어지는 법(예: 린이 문고리를 잡는 동작 중간에 다음 컷으로 — 다음 컷은 같은 동작의 손 클로즈업에서 시작)"},
 "prompt": "Seedance에 보낼 영어 프롬프트(대사는 한국어 원문 그대로 따옴표)",
 "prompt_ko": "같은 프롬프트의 한국어판 — 머리말(SHOT: FRAME: LIGHT: CHARACTERS: HANDS: ACTION 0-3s: DIALOGUE: CONTINUITY: ANATOMY:)은 영어 그대로, 내용만 한국어로 빠짐없이",
 "director_note": "반영한 메모·교훈",
 "voice_lines": [{"speaker": "린", "text": "대사 그대로(괄호 지문 빼고)", "tags": "[nervous] [whispers]", "direction": "작게 떨리며 시작 → 끝에서 목소리가 갈라지며 높아짐"}],
 "frame_first": {"prompt": "첫 장면 사진용 영어 프롬프트: 인물 고정 묘사·의상·자세·첫 표정·장소·조명·구도"},
 "use_end_frame": false, "frame_last": {"prompt": "끝 장면이 중요할 때만: 마지막 순간의 자세·표정·위치"},
 "continue_prev": false, "sheet": __SHEET__}"""
SHEET_SCHEMA = """{"purpose": "이 쇼트의 서사적 목적(관객이 반드시 알아야 할 것·이야기에서 하는 역할)",
   "script_facts": ["대본에 적힌 사실만(대사·행동·장소·시간)"], "director_choices": ["감독이 정한 연출(대본에 없는 것)과 그 이유"],
   "time_position": "현재|과거 회상|미래 + 직전 사건과의 관계·전환 장치",
   "characters": [{"name": "바이블 이름 그대로", "look": "외형(얼굴·헤어·메이크업, 이전 컷 대비 변화)", "costume": "의상·소품·손에 든 것과 위치", "expression": "표정·시선(무엇을 보는지)"}],
   "location": "장소·공간 구조·식별 특징", "time_weather": "시간대·계절·날씨", "background": "엑스트라·차량·배경 움직임",
   "action": [{"t": "0-2", "do": "보이는 행동(시작→진행→끝)"}], "emotion": "시작 감정 → 끝 감정(보이는 표정·몸짓으로)",
   "dialogue": [{"t": "2-5", "who": "말하는 인물", "line": "대사 그대로", "how": "말투·몸짓"}],
   "shot": "EWS|WS|MS|CU|ECU|리액션", "angle": "아이레벨|로우|하이|오버숄더|버드아이", "movement": "고정|돌리 인/아웃|트래킹|팬|틸트|크레인|핸드헬드|드론",
   "lens_focus": "화각·심도·초점 대상·초점 이동", "color": "색온도·주색/보조색·채도·피부색", "mood_texture": "무드·질감·사실성",
   "sound": {"amb": "공간음", "foley": "폴리", "sfx": "효과음", "dialogue": "대사 거리감·방향", "music": "없음(편집에서 깖)", "silence": "정적이 필요한 순간"},
   "editing": "길이·컷 지점·매치컷/J컷/L컷·리듬", "start_frame": "시작 프레임(앞 컷 끝과 이어지는 상태)", "end_frame": "끝 프레임(인물 위치·자세·시선, 다음 컷 연결)",
   "continuity": "앞뒤 컷과 맞출 것(인물·의상·소품·공간·동작·빛·감정, 화면 방향·180도·시선 일치)",
   "constraints": "생성 때 반드시 지킬 조건", "quality_check": "생성 후 볼 것(얼굴 변형·손·립싱크·소품·연속성)", "fallback": "생성이 어려우면 대체 쇼트(다른 앵글·리액션·소품 클로즈업)"}"""

VIDEO_GRAMMAR = """[영상 제작 문법 — 모든 컷은 이 기준으로 설계하고, sheet(한국어 쇼트별 제작 지시서)에 빠짐없이 적는다]
원칙
1. 대본에서 확인되는 사실(script_facts)과 감독이 설계한 연출(director_choices)을 구분한다. 대본에 없는 것을 사실처럼 쓰지 않는다.
2. 모든 쇼트에는 명확한 서사적 목적(purpose)이 있다.
3. 카메라 무빙과 구도는 인물의 감정과 사건의 목적에 맞춰 정한다(이유를 director_choices에).
4. 프롬프트는 구체적이고 명확한 긍정문. 추상적인 감정어 대신 실제로 보이는 행동·표정을 묘사한다.
5. 바이블 레퍼런스(인물·장소·소품)의 고정 묘사를 그대로 쓰고, 앞 컷의 끝 상태와 이어지게 한다.
6. 시간 이동(회상·미래)과 외형 변화에는 시청자가 알아볼 연결 장치(전환·색·소리·소품)를 설계한다.
7. 생성 전 개연성을 따지고(constraints), 생성 후 볼 검수 기준(quality_check)과 대체 쇼트(fallback)를 정해 둔다.
설계 항목: 서사(목적·감정과 갈등·시간 위치) / 인물(바이블 ID·외형·의상·소품·표정·시선·행동·대사와 립싱크) /
환경(장소·시간·날씨·배경 활동) / 촬영(쇼트 크기·앵글·무빙·렌즈와 심도·구도) / 조명(광원 방향·노출과 대비) /
색채(색온도·팔레트·무드·질감) / 음향(AMB·FOLEY·SFX·DIALOGUE·MUSIC·SILENCE, J컷·L컷) / 편집(길이·컷 지점·리듬) /
연속성(인물·의상 소품·공간·동작·빛과 시간·감정 — 시작·끝 프레임을 적고 앞 컷 끝과 비교) /
고급(모션 타이밍 초 단위, 화면 방향 유지, 시선 일치, 180도 규칙, 액션 매치, 초점 이동, 대사 주인 지정, 생성 조건, 대체 쇼트).
sheet는 대표가 읽는 한국어 지시서다: 항목마다 짧고 구체적으로(한두 줄). 구도·조명·동선·다음 컷 연결은 staging에 적고 sheet에서 되풀이하지 않는다.
영어 prompt는 아래 [프롬프트 꼼꼼함]의 머리말 순서 그대로 쓰되, sheet와 같은 내용이어야 한다(WHO=CHARACTERS·HANDS, WHERE·WHEN=FRAME·LIGHT, WHAT·EMOTION=ACTION, SOUND=DIALOGUE·현장음, CONTINUITY·END FRAME=CONTINUITY)."""

CUT_SCHEMA = CUT_SCHEMA.replace("__SHEET__", SHEET_SCHEMA)

# ---------------- 쇼트 방식(대표 결정 2026-11-29): 소리는 길게, 화면은 번갈아
# 화마다 '만드는 방식'을 고른다(app_settings.shot_mode.episodes = 쇼트 방식으로 만들 화 id 목록). 기본은 지금의 컷 방식.
SHOT_FIELD = '{"role": "main|cover", "kind": "말하기|넓은 화면|동작|반응|손·소품", "speaker": "말하는 인물(말하기만)", "over": "덮을 주 화면 쇼트 code(cover만)", "at": 1.5, "len": 2.0, "narration": [{"speaker": "화자", "text": "내레이션 그대로", "tags": "[calm]", "at": 0.5}], "song": {"song_id": "노래하는 쇼트만", "from": 12.3, "to": 18.3}}'
SHOT_RULES = """[쇼트 방식 — EP02식 짧은 쇼트(대표 결정 2026-11-30). 아래 규칙이 위 [컷 설계 규칙]·[영상 제작 문법]의 길이·연결·프롬프트 규칙보다 우선한다]
목표: 잘 만든 드라마처럼 화면은 2~4초마다 바뀌고, 쇼트 하나는 단순해서 AI 영상이 망가지지 않는다.
1화 시범에서 실제로 나온 결함과 원인 — 다시 만들지 않는다:
  팔 4개(역광 실루엣 두 명이 겹침) / 펜을 쥔 채 펜이 또 떨어짐(펜을 든 첫 장면에서 '내려놓기'를 시킴) /
  서류를 들고 있는데 또 넘김(한 손으로 들기+넘기기) / 같은 인물이 둘(팔만 나오는 인물의 전신 묘사를 프롬프트에 넣음) /
  6~7초 쇼트에 0-1s·1-3s·3-6s 동작을 여러 개 넣음.


[명감독 연출 — 대표 요청(2026-11-30): EP02·참고 유튜브를 넘어 봉준호 감독 같은 명감독의 연출. 규칙을 지키는 것만으로는 부족하다 — 쇼트마다 이유가 있어야 한다]
EP02에서 실제로 효과가 컸던 것(대표가 준 기준 영상을 쇼트별로 본 결과):
  - 전경 깊이: 화면 앞에 흐린 어깨·머리카락·소품·문틀이 걸린 '더러운 프레임'이 많아 실제 촬영처럼 보인다.
  - 동기 있는 빛과 얕은 심도: 창·스탠드·촛불 같은 화면 안 광원에서 오는 빛, 85mm 얕은 심도로 배경이 녹는다.
  - 소품이 이야기를 한다: 반지·열쇠·편지·사진 인서트가 감정의 정점에 온다.
  - 감정 정점에서는 얼굴 클로즈업을 오래(3~4초) 붙잡고, 그 앞뒤는 짧게 — 리듬의 대비.
  - 씬 끝은 큰 공간 속 작은 인물의 넓은 화면이나 소품 ECU로 감정에 '도장'을 찍는다.
1화 S03(1.47)에서 부족했던 것: 정면·눈높이·고정·평평한 형광등의 깨끗하지만 밋밋한 화면이 이어졌다. 결함은 없었지만 '찍힌 영화'처럼 보이지 않았다.

설계 순서:
1) 씬 비전부터: 씬마다 plan에 아래를 먼저 정하고, 쇼트는 이것을 실행한다(한국어, 구체적으로).
   vision 이 씬을 그림 한 장으로 — 인물 관계·힘의 차이를 공간·높이·거리로 어떻게 보여 주는가(한 문장)
   motif 이 씬에서 의미를 실어 나르는 소품·이미지 하나와 그것이 나오는 쇼트(심고 → 거두기)
   light 화면 안 광원·빛의 성격·색(씬 안에서 방향은 유지, 감정이 바뀌면 밝기·대비만)
   open_image 씬 첫 쇼트 — 뻔한 설정 와이드 대신 궁금증을 만드는 이미지
   close_image 씬 마지막 쇼트 — 감정을 도장 찍는 이미지
   rhythm 어디서 짧게 끊고(1.5~2초) 어디서 오래 붙잡는지(3~4초)
2) 쇼트마다 sheet.purpose에 '왜 이 크기·이 각도·이 순간인가'를 한 문장으로. 이유가 없는 쇼트는 빼거나 바꾼다.

연출 도구(씬마다 적어도 셋을 쓴다):
- 깊이와 전경: 주 화면의 절반 이상은 전경-중경-배경 층을 둔다. 전경은 우선 사물(마이크 스탠드, 물병, 명패, 문틀, 유리, 커튼, 화분)로 —
  사람 어깨 전경은 오버숄더에서만(인원수에 센다). FRAME에 "soft out-of-focus microphone stand in the left foreground"처럼 적고 첫 장면 사진에도 같게.
- 높이와 힘: 카메라 높이가 관계를 말한다. 평가하는 사람·힘 있는 사람은 살짝 로우앵글, 평가받는 사람·작아진 사람은 하이앵글.
  관계가 뒤집히는 순간 앵글도 뒤집는다. 정면 눈높이 고정 쇼트를 세 번 연달아 쓰지 않는다.
- 프레임 속 프레임: 문틀·창·거울·유리·복도로 인물을 가두면 고립·감시·거리감이 생긴다.
- 거리와 여백: 고립·압박은 인물을 화면 가장자리에 두고 큰 빈 공간을, 친밀·흔들림은 가까운 CU와 얕은 심도로.
- 정보의 순서: 원인보다 반응을 먼저 보여 궁금하게 하거나(놀란 얼굴 → 그 이유인 소품), 소품을 먼저 심어 두고 나중에 되돌린다.
- 렌즈·심도: 감정 CU는 85mm 얕은 심도, 공간·관계는 24~35mm 깊은 심도. SHOT 줄에 렌즈를 적는다.
- 동기 있는 빛: LIGHT는 화면 안 광원으로 적는다("warm window light from screen left", "cold overhead fluorescent with a soft shadow on the right cheek").
  평평한 전면광만 쓰지 않는다 — 얼굴 한쪽에 부드러운 그늘(모델링)을 둔다. 같은 씬은 같은 광원 방향.
- 웃음과 긴장의 박자(이 시리즈는 코미디+드라마): 웃긴 순간은 반응 쇼트를 한 박자 늦게, 어색한 정적을 화면으로 버틴다.
  긴장은 쇼트 크기를 점점 가깝게(WS → MS → CU → ECU).
- 카메라 움직임은 감정이 바뀔 때만: 깨달음·압박에는 아주 느린 푸시인, 고립에는 느린 풀백. 이유 없는 움직임은 고정.
그래도 지킬 것(AI 영상의 한계): 아래 [쇼트 나누기]의 한 쇼트 한 동작, 화면 속 1명 기본, 손 동작 인서트 분리, 3명 이하는 그대로다.
연출은 구도·각도·빛·전경·렌즈·순서로 하고, 동작을 복잡하게 하지 않는다.

[쇼트 나누기]
- 쇼트 하나 = 보이는 동작 하나 + 표정 변화 많아야 하나. 대본의 행동이 여러 비트면(본다 → 넘긴다 → 고개를 든다) 쇼트를 여러 개로 나눈다.
- 생성 길이(seconds): 동작·넓은 화면 4~5초, 반응·손 인서트(덮는 쇼트) 4초, 말하기는 대사 길이 + 1초(최대 10초).
  편집에서 화면에 보이는 길이는 2~4초가 기본이다: 말하기 쇼트가 5초를 넘으면 그 위에 덮는 쇼트(반응·손·넓은 화면)를 반드시 놓아
  화면이 4초 넘게 같은 쇼트에 머물지 않게 한다(말하기 6초 → 덮기 1개 이상, 9초 → 2개 이상).
- 손으로 물건을 다루는 동작(펜 놓기·서류 넘기기·휴대폰·팔찌 만지기·가방 던지기·마이크 잡기)은 따로 '손·소품' 쇼트로 찍는다
  (말하는 중이면 덮는 쇼트, 대사 없는 순간이면 주 화면 '동작' 쇼트). 얼굴·말하기 쇼트에서는 손이 화면 밖(MCU보다 가깝게)이거나 움직이지 않는다.
- 한 손에는 한 가지 일만. 물건을 든 손으로 다른 일을 시키지 않는다. 손에 든 물건의 상태(들고 있음 → 놓음)는 한 쇼트에서 많아야 한 번 바뀌고,
  그 쇼트의 첫 장면 사진은 바뀌기 전 상태, 다음 쇼트의 첫 장면은 바뀐 뒤 상태다.
- 화면 속 인물은 1명이 기본. 2명이면 한 명은 흐린 전경의 어깨·뒷머리(얼굴 안 보임)이거나 넓은 화면에서 확실히 떨어져 선다.
  역광 실루엣 인물 둘을 겹치게 두지 않는다. 3명 넘게 한 화면에 두지 않는다(군중은 넓은 화면에서 흐리게).
- 카메라 움직임은 쇼트마다 하나(고정·느린 푸시인·느린 팬 중) 또는 고정. 빠른 움직임·핸드헬드는 쓰지 않는다.
- 구도를 섞는다: 한 씬 안에서 같은 샷 크기·같은 앵글을 세 번 연달아 쓰지 않는다. 씬마다 적어도 세 종류
  (ECU·CU 얼굴, MCU, 오버숄더(전경 어깨 흐림), 손·소품 인서트, 넓은 화면, 로우·하이 앵글, 전경 흐림 프레이밍 중).

[주 화면·덮는 쇼트]
- 주 화면(shot.role "main"): 편집 타임라인에 순서대로 놓이고 그 쇼트의 소리(대사·현장음)가 끊기지 않고 흐른다.
  · 말하기(kind "말하기"): 말하는 사람 한 명이 화면의 주인(CU·MCU·오버숄더). 그 사람의 대사 한 줄~한 덩어리를 처음부터 끝까지.
    두 사람이 주고받으면 말하는 사람이 바뀔 때마다 쇼트를 나눈다. shot.speaker에 말하는 인물.
  · 넓은 화면(kind "넓은 화면"): 씬 시작의 공간 소개, 위치 관계(4~5초). 대사가 없거나 아주 짧다.
  · 동작(kind "동작"): 대사 없는 행동 하나(4~5초).
- 덮는 쇼트(shot.role "cover"): 대사 없이 정확히 4초(seconds 4). 편집에서 주 화면의 소리는 그대로 두고 화면만 잠깐 바꿨다가 돌아간다.
  · kind "반응"(듣는 사람의 표정·시선 변화), "손·소품"(손·반지·펜·서류·휴대폰 인서트 클로즈업), "넓은 화면"(위치 관계).
  · shot.over = 덮을 주 화면 쇼트의 code, shot.at = 그 주 화면 시작에서 몇 초 뒤부터(0.8 이상), shot.len = 덮는 길이(1.5~3초, 주 화면 끝을 넘지 않게).
  · 덮는 쇼트는 말하지 않는다: dialogue는 빈 문자열, voice_lines는 [], 프롬프트 DIALOGUE 줄은 "DIALOGUE: none — nobody speaks; mouth closed, silent reaction only".
  · 덮는 쇼트의 cut_no는 덮을 주 화면 바로 뒤 번호. 반응 쇼트의 표정은 그 순간 주 화면 대사에 대한 반응으로 적는다.
- 화면 방향: 같은 씬에서 두 인물의 좌우(180도 규칙)와 시선 방향을 모든 쇼트에서 지킨다. staging.composition에 적는다.
- 쇼트는 각도가 바뀌므로 continue_prev는 늘 false. 대신 의상·소품 상태·빛 방향·감정 온도는 sheet.end_frame → 다음 쇼트 frame_first로 이어 받는다.
- 내레이션(대본에 V.O.·(V.O)·VO·내레이션·NA·(소리)·(목소리)·(전화)처럼 화면 밖 목소리로 적힌 줄): 영상 대사(dialogue·voice_lines·DIALOGUE 줄)에 넣지 않는다.
  그 내레이션이 흐를 주 화면 쇼트의 shot.narration에 [{"speaker": "화자", "text": "대사 그대로", "tags": "ElevenLabs 감정 태그", "at": 0.5}]로 넣는다.
  내레이션 동안의 화면은 넓은 화면·동작 쇼트로, seconds는 내레이션 길이(한국어 초당 약 6자 + 1초)보다 길게(최대 10초, 넘으면 쇼트를 이어서 두 개로). 대사 한 글자도 바꾸지 않는다.
- 씬 길이 = 주 화면 쇼트 seconds의 합(덮는 쇼트는 길이에 더해지지 않는다).
- staging.connect에는 '어디서 화면이 바뀌는지'를 적는다(예: "심사위원 대사 '녹음은' 직후 서류 넘기는 손 인서트로 2초 덮기").
- 표정(expression_beats): 쇼트마다 1~2개(시작 → 끝). 2~3초마다 바꾸지 않는다.

[쇼트 프롬프트 — 첫 문단(장면)부터, 그다음 보이는 것과 움직이는 것(대표 지적 2026-11-30: 프롬프트에 앞부분이 없어 장면·인물이 전달되지 않았다)]
영어 prompt는 아래 머리말 순서로, 1,000자 안팎(주 화면 800~1,200자, 덮는 쇼트 600~900자). 대표 지시(12/3): 하지 말라는 말 위주가 아니라 꼭 들어가야 하는 것만으로 간결하게.
[꼭 들어가야 하는 것 — 감독이 반드시 정해서 쓴다]
  · 장소: 어디인지 한 줄(이 씬의 같은 자리·같은 빛)
  · 구도: 샷 크기·카메라 높이·인물의 화면 위치
  · 무빙: 고정 또는 움직임 하나(방향·속도)
  · 시선: 누구를/어디를 보는지, 화면의 어느 쪽인지(앞 쇼트와 맞게)
  · 표정: 시작 → 끝(보이는 근육·눈으로)
  · 행동: 동작 하나 + 그 뒤 반응, 실제 속도. 시간은 처음/중간/끝만
  · 연결: 앞 쇼트 끝의 자세·손·시선에서 그대로 이어 시작하고, 다음 쇼트가 이어받을 자세로 끝난다(대표 지적: 연결 동작이 부자연스러운 게 많다)
- 금지 문장은 꼭 필요할 때만 한두 개. 금지어를 늘어놓으면 모델이 그 단어에 끌려간다.
- SHOT 뒤에 "One continuous shot, no cuts, same camera position and background throughout."
SCENE: 첫 문단(2~3문장). "Photorealistic live-action Korean drama scene, cinematic film still quality, clean clear skin on every face." + 장소·시간·분위기 한 줄 +
  화면 속 인물마다 누구인지(이름 없이: 나이·성별·얼굴형·머리·의상의 핵심, 바이블 그대로) + 이 순간의 이야기와 감정 한 문장(왜 이 표정·동작인지).
  화면 밖 인물은 적지 않는다.
SHOT: 샷 크기·카메라 높이·앵글·렌즈(한 문장)
CAMERA: 고정 또는 움직임 하나(종류·방향·속도, 예: "static locked-off, no zoom, no shake")
FRAME: 화면에 보이는 사람 수를 숫자로("Exactly 1 person in frame") + 각자의 화면 위치·얼굴 방향. 흐린 전경 어깨도 사람 수에 센다.
LIGHT: 빛 방향·색(한 문장, 씬 안에서 같게)
CHARACTERS: 화면에 보이는 인물·부분만. 얼굴이 보이면 바이블 고정 묘사의 핵심(나이·얼굴형·머리·안경 등)과 의상을 1~2문장으로.
  손만 보이면 손·소매·장신구만. 화면 밖 인물의 이름·묘사는 쓰지 않는다(대화 상대는 "an unseen person off-screen left"처럼만).
  얼굴·바스트 쇼트에는 체형 묘사를 넣지 않는다(nsfw 차단). 바이블 전신 묘사를 통째로 옮기지 않는다.
SETTING: 화면에 보이는 배경만 한 문장(같은 장소 전체 설명·다른 장소 설명은 넣지 않는다)
HANDS: 손이 화면에 보일 때만 — 왼손·오른손 각각의 상태(무엇을 들었는지). 쇼트 동안 바뀌면 한 번만, 바뀌기 전·후를 적는다. 손이 안 보이면 "hands out of frame".
ACTION: 동작 하나를 한두 문장으로. 0-1s·1-3s 같은 시간 구간으로 쪼개지 않는다. 실제 속도로, 단순하게.
EXPRESSION: 시작 표정 → 끝 표정(보이는 근육·시선으로)
DIALOGUE: 화자·한국어 원문 따옴표·목소리(말하기 쇼트만) / 덮는 쇼트는 none
CONTINUITY: 시작 상태(=첫 장면 사진) 한 문장, 끝 상태(다음 쇼트가 이어받음) 한 문장
- frame_first.prompt(첫 장면 사진): 2~4문장. 프롬프트의 FRAME과 인원수·인물 위치·자세·손에 든 것이 정확히 같게. 사진에도 화면 밖 인물은 넣지 않는다.
  전경 사물·렌즈·심도·빛의 방향과 색도 프롬프트의 SHOT·FRAME·LIGHT와 같게 사진에 적는다(사진이 화면의 '룩'을 정한다).
- 한국어 sheet(제작 지시서)는 지금처럼 빠짐없이 쓴다: 대본 사실·연출 의도·앞뒤 연결·시작·끝 프레임. 줄이는 것은 영상 모델에 보내는 영어 prompt뿐이다.
- 프롬프트 끝에는 소리 규칙 문장을 붙인다.

[감독이 끝까지 책임진다 — 대표 마지막 지시(2026-11-30): EP02·참고 유튜브처럼 영화·드라마 같은 시선·동작·구도·무빙·대화·내레이션]
1화 1~3씬(1.48)에서 실제로 나온 실수 — 다시 하지 않는다:
  - 숨 고르는 동작 하나를 같은 뒷모습 쇼트 두 개(크기만 다름)로 쪼갰다 → 같은 그림 반복. 작은 비트(숨·어깨·눈 깜빡임)는 쇼트 안에서 끝낸다.
  - '정체불명'을 위해 얼굴을 윗입술 선에서 잘랐다 → 미완성 화면. 얼굴은 역광 실루엣·그림자·초점 밖·뒷모습·오버숄더로 숨긴다. 화면 가장자리가 얼굴 가운데를 지나가지 않는다.
  - 왼손목 팔찌를 오른손 엄지로 쓸게 했다 → 오른손이 두 개. 손 인서트는 손 하나만 움직이고, 카메라 위치·어느 손·손등/손바닥·엄지 방향을 적는다.
  - 대본에 없는 바닥 그림자 쇼트를 끼웠다 → 안전 검사에 걸리고 흐름이 끊김. 대본에 없는 장면을 만들지 않는다(연출은 대본 사실 위에서).
원칙:
1) 원고(대본)의 사실(누가·어디서·무엇을·대사)이 기준이다. 작가실 정리본의 '화면 처리'(자르기·새 장소·세부 손동작)는 제안이다 — 장면 의도에 맞으면 쓰고, 화면을 해치면 감독이 더 좋은 방법을 고른다.
2) 드라마 대화 문법: 주고받는 대화는 오버숄더·리버스로, 시선(eyeline)이 서로 맞게(왼쪽 인물은 오른쪽을, 오른쪽 인물은 왼쪽을). 듣는 사람의 반응 쇼트로 리듬을 만든다.
3) 내레이션·화면 밖 목소리(스태프 호출·전화·V.O.)는 shot.narration에 넣고, 화면은 그 목소리에 반응하는 연기(목소리가 들리는 순간 멈칫·고개)를 ACTION에 적는다.
   narration.at은 화면의 그 반응 순간에 맞춘다. 목소리가 화면 반응보다 먼저 들리게(0.2~0.5초).
4) 카메라 무빙은 감정이 움직일 때 아주 느리게 하나(푸시인·풀백·패닝). 무빙이 있는 쇼트는 시작·끝 프레이밍을 적는다.
5) 쇼트 수는 대본의 정보량에 맞춘다: 정보가 없는 쇼트(같은 그림 반복·장식용 인서트)는 만들지 않는다. 모든 쇼트는 새로운 정보나 감정을 준다.
6) 영상이 나온 뒤에는 감독이 직접 판정한다: 검사원은 사실만 보고하고, 다시 만들지·어떻게 고칠지는 감독이 씬 비전에 맞춰 정한다.

"""


def shot_mode(ctx, ep=None):
    """이 화를 쇼트 방식으로 만드는가. 대표 결정(11/30): 모든 화의 기본 = 쇼트 방식(EP02식).
    예전 컷 방식은 설정 shot_mode.cut_episodes(컷 방식으로 만들 화 id 목록)에 넣은 화만, 또는 shot_mode.default가 false면 예전처럼 고른 화만."""
    e = ep or (ctx.get("episode") or {}).get("id")
    if not e:
        return False
    if setting(ctx, "shot_mode", "default", True) is False:
        eps = setting(ctx, "shot_mode", "episodes", []) or []
        return str(e) in {str(x) for x in eps}
    return str(e) not in {str(x) for x in (setting(ctx, "shot_mode", "cut_episodes", []) or [])}


def shot_of(c):
    sh = (c.get("staging") or {}).get("shot") if isinstance(c.get("staging"), dict) else None
    return sh if isinstance(sh, dict) else None


def shot_fix(c):
    """감독이 낸 쇼트를 저장 형식으로: shot은 staging.shot에, 덮는 쇼트는 대사 없이 4초, 쇼트는 앞 쇼트에서 이어 시작하지 않는다."""
    sh = c.pop("shot", None)
    st = c.get("staging") if isinstance(c.get("staging"), dict) else {}
    if not isinstance(sh, dict):
        sh = st.get("shot") if isinstance(st.get("shot"), dict) else {}
    role = "cover" if str(sh.get("role") or "").lower() == "cover" else "main"
    sh["role"] = role
    sh["kind"] = sh.get("kind") or ("반응" if role == "cover" else ("말하기" if (c.get("dialogue") or "").strip() else "동작"))
    if role == "cover":
        c["seconds"] = 4
        c["dialogue"] = ""
        c["voice_lines"] = []
        try:
            sh["at"] = round(max(0.3, float(sh.get("at") or 1.0)), 2)
            sh["len"] = round(max(1.0, min(3.5, float(sh.get("len") or 2.0))), 2)
        except (TypeError, ValueError):
            sh["at"], sh["len"] = 1.0, 2.0
        sh["narration"] = []
        sh.pop("song", None)
    else:
        sh.pop("over", None); sh.pop("at", None); sh.pop("len", None)
        sg = sh.get("song") if isinstance(sh.get("song"), dict) else None
        try:
            if sg and sg.get("song_id"):
                f0, t0 = round(max(0.0, float(sg.get("from") or 0)), 2), round(float(sg.get("to") or 0), 2)
                sh["song"] = {"song_id": str(sg["song_id"]), "from": f0, "to": t0} if t0 - f0 >= 2 else None
            else:
                sh["song"] = None
        except (TypeError, ValueError):
            sh["song"] = None
        if not sh.get("song"):
            sh.pop("song", None)
        nar = sh.get("narration") if isinstance(sh.get("narration"), list) else []
        sh["narration"] = [{k: v for k, v in n.items() if k in ("speaker", "text", "tags", "at", "path", "seconds", "voice", "error")}
                           for n in nar if isinstance(n, dict) and (n.get("text") or "").strip()]
    c["continue_prev"] = False
    c["use_end_frame"] = False if role == "cover" else bool(c.get("use_end_frame"))
    c["staging"] = {**st, "shot": sh}
    return c


ANATOMY_LINE = ("ANATOMY: Only the people stated in FRAME appear, each person exactly once. Each person has two arms and two hands with five fingers. "
                "Every object exists once and stays consistent (no duplicated props, nothing appears or vanishes).")
PROMPT_HEADS = ["SHOT", "CAMERA", "FRAME", "LIGHT", "CHARACTERS", "BODY", "HANDS", "ACTION", "CONTINUITY"]


def missing_heads(prompt):
    """프롬프트에 빠진 머리말(구도·카메라·몸·손·구간 동작·연결 등)."""
    p = prompt or ""
    return [h for h in PROMPT_HEADS if not re.search(rf"(?mi)^\s*{h}\S*\s*[:：]" if h != "ACTION" else r"(?mi)^\s*ACTION[^:\n]*:", p)]


HAND_PROP = r"\b(pens?|papers?|documents?|sheets?|files?|phones?|bags?|bracelets?|cups?|bottles?|mic(?:rophone)?s?|cards?|letters?)\b"
HAND_VERB = r"\b(pick|picks|put|puts|lay|lays|lower|lowers|turn|turns|flip|flips|place|places|drop|drops|grab|grabs|lift|lifts|raise|raises|open|opens|close|closes|throw|throws|toss|tosses|hand|hands|write|writes|tap|taps|touch|touches|adjust|adjusts)\b"
_COUNT = {"no": 0, "one": 1, "two": 2, "three": 3, "four": 4}


def frame_count(text):
    m = re.search(r"(?i)exactly\s+(\d+|no|one|two|three|four)\s+(?:people|persons?)", text or "")
    if not m:
        return None
    v = m.group(1).lower()
    return int(v) if v.isdigit() else _COUNT.get(v)


HEADS_RE = r"(?:^|(?<=[\s.]))(?:SCENE|SHOT|CAMERA|FRAME|LIGHT|CHARACTERS|SETTING|BODY|HANDS|ACTION|EXPRESSION|DIALOGUE|CONTINUITY|ANATOMY|SOUND|LOOK|BACKGROUND|LOCATION)\b[^:\n]{0,20}[:：]"


def head_line(prompt, head):
    """프롬프트의 머리말 한 칸 내용(줄이 나뉘어 있어도, 한 줄에 이어 써 있어도)."""
    p = prompt or ""
    m = re.search(rf"(?:^|(?<=[\s.])){head}\b[^:\n]{{0,20}}[:：]", p)
    if not m:
        return ""
    rest = p[m.end():]
    n = re.search(HEADS_RE, rest)
    return (rest[:n.start()] if n else rest).strip()


def shot_lint(c, covers_of=None):
    """쇼트 하나의 기계적 점검(쇼트 방식). 1화 시범 결함의 원인이 된 패턴을 찾는다 → 연결·제작 가능성 점검이 반드시 고친다."""
    p = c.get("prompt") or ""
    sh = shot_of(c) or (c.get("shot") if isinstance(c.get("shot"), dict) else {}) or {}
    cover = str(sh.get("role") or "") == "cover"
    out = []
    lim = 950 if cover else 1250   # 12/3 대표: 1,000자 안팎
    core = prompt_core(p)
    if len(core) > lim:
        out.append(f"영어 프롬프트 {len(core)}자(고정 문장 빼고) — {lim}자 이하로(화면에 보이는 것·움직이는 것만)")
    act = head_line(p, "ACTION")
    if len(re.findall(r"\bACTION\s*\d", p)) > 1 or len(re.findall(r"\b\d+(?:\.\d+)?\s*[-–~]\s*\d+(?:\.\d+)?\s*s\b", act)) > 1:
        out.append("ACTION을 시간 구간으로 쪼갬 — 동작 하나로(여러 비트면 쇼트를 나눠야 함)")
    ff = c.get("frame_first") if isinstance(c.get("frame_first"), dict) else {}
    n1, n2 = frame_count(head_line(p, "FRAME") or p), frame_count(ff.get("prompt"))
    if n1 is not None and n2 is not None and n1 != n2:
        out.append(f"사진 인원({n2}명)과 프롬프트 FRAME 인원({n1}명)이 다름")
    kind = str(sh.get("kind") or "")
    if kind == "말하기" and re.search(HAND_PROP, act, re.I) and re.search(HAND_VERB, act, re.I):
        out.append("말하기 쇼트에 손·소품 동작 — 손 인서트(덮는 쇼트)로 따로 찍고 여기서는 손을 화면 밖·정지로")
    hands = head_line(p, "HANDS")
    for side in ("left", "right"):
        seg = " ".join(re.findall(rf"(?i){side} hand[^.;]*", hands))
        if re.search(r"(?i)\b(holds?|holding|grips?|clutch)", seg) and re.search(r"(?i)\b(turns?|flips?|writes?|types?|scrolls?|opens?)\b", seg):
            out.append(f"{'왼' if side == 'left' else '오른'}손이 물건을 든 채 다른 일까지 함 — 한 손에 한 가지 일")
    if not head_line(p, "SCENE"):
        out.append("프롬프트 첫 문단 SCENE 줄이 없음 — 실사 드라마 화면·장소·시간·화면 속 인물(누구·나이·생김새 핵심·의상)·이 순간의 이야기와 감정을 먼저 적는다")
    fr = (head_line(p, "FRAME") + " " + head_line(p, "SHOT")).lower()
    if re.search(r"(top|upper|frame|bottom)[- ]?edge[^.]{0,40}(cut|crop|at|through)[^.]{0,40}(lip|nose|mouth|eye|cheek|brow|forehead|chin)", fr) or \
            re.search(r"(eyes?|nose|face)[^.]{0,30}(never|not|out of|outside)[^.]{0,20}(enter|in|of)?[^.]{0,10}frame", fr):
        out.append("얼굴을 화면 가장자리로 자름 — 미완성 화면처럼 보인다. 얼굴을 숨기려면 역광 실루엣·그림자·초점 밖·뒷모습·오버숄더로(얼굴은 다 들어오거나 다 빠지게)")
    if kind == "손·소품":
        moving = [sd for sd in ("left", "right") if re.search(rf"(?i){sd} (hand|thumb|fingers?)[^.;]*\b(moves?|slides?|glides?|lifts?|drops?|pulls?|rubs?|touch\w*|strok\w*|twist\w*|reach\w*|grip\w*)", hands + " " + act)]
        if len(moving) == 2:
            out.append("손 인서트에서 두 손이 함께 움직임(엇갈림) — 손 하나만 움직이고 다른 손은 정지·화면 밖으로(오른손 두 개 같은 결함의 원인)")
        if not re.search(r"(?i)palm|back of (the|her|his) hand|knuckles|thumb (points?|on the|side)|seen from|viewed from|camera (is )?(in front|behind|above|beside)", hands + " " + head_line(p, "SHOT") + " " + head_line(p, "FRAME")):
            out.append("손 인서트에 보는 방향이 없음 — 카메라 위치(앞·옆·위), 어느 손인지, 손등/손바닥이 보이는지, 엄지 방향을 적는다")
    if not cover and kind == "말하기" and float(c.get("seconds") or 0) > 5.5 and covers_of is not None and not covers_of.get(c.get("code")):
        out.append(f"말하기 쇼트 {c.get('seconds')}초인데 덮는 쇼트가 없음 — 화면이 4초 넘게 머묾(반응·손 인서트로 덮기)")
    return out


FG_RE = re.compile(r"(?i)\b(foreground|out-of-focus|out of focus|over[- ]the[- ]shoulder|framed (?:by|through)|through (?:the|a) (?:doorway|door|window|glass))")
FLAT_SHOT_RE = re.compile(r"(?i)\beye[- ]level\b")


def prompt_core(p):
    """자동 검사용 길이: 모든 쇼트에 붙는 시리즈 고정 문장(ANATOMY 줄·소리 규칙)은 빼고 잰다."""
    return "\n".join(ln for ln in (p or "").splitlines()
                     if not re.match(r"\s*(ANATOMY\s*:|No background music)", ln, re.I)).strip()


def craft_lint(cuts):
    """씬 단위 연출 검사(명감독 연출): 전경 깊이가 있는 주 화면이 절반 미만 / 정면 눈높이 고정 쇼트 3번 연속 → 씬 첫 쇼트에 적는다."""
    out = {}
    by = {}
    for c in cuts:
        by.setdefault(inum(c.get("scene_no") or 0), []).append(c)
    for sc, cs in by.items():
        cs = sorted(cs, key=lambda c: inum(c.get("cut_no") or 0))
        mains = [c for c in cs if str((shot_of(c) or {}).get("role") or "main") != "cover"]
        if len(mains) >= 3:
            fg = [c for c in mains if FG_RE.search(head_line(c.get("prompt") or "", "FRAME") or "")]
            if len(fg) * 2 < len(mains):
                out.setdefault(mains[0].get("code"), []).append(
                    f"S#{sc} 연출: 전경 깊이가 있는 주 화면이 {len(fg)}/{len(mains)}개 — 절반 이상은 흐린 전경 사물(소품·문틀·유리) 또는 오버숄더를 FRAME과 사진에 둔다")
        for a, b in zip(mains, mains[1:]):   # 같은 인물·같은 방향·같은 자세의 주 화면이 연달아(크기만 다른 같은 그림)
            ra, rb = set(a.get("reference_names") or []), set(b.get("reference_names") or [])
            sa, sb = (head_line(a.get("prompt") or "", "SHOT") or "").lower(), (head_line(b.get("prompt") or "", "SHOT") or "").lower()
            side = lambda x: "behind" if re.search(r"behind|from the back|rear", x) else "profile" if "profile" in x else "front" if re.search(r"front|frontal|facing camera", x) else ""
            if ra and ra == rb and side(sa) and side(sa) == side(sb) and not (a.get("dialogue") or "").strip() and not (b.get("dialogue") or "").strip():
                out.setdefault(b.get("code"), []).append(
                    f"S#{sc} 반복: {a.get('code')}와 같은 인물·같은 방향({side(sa)})·대사 없는 화면이 연달아 옴 — 같은 그림을 크기만 바꿔 반복하지 말고, 그 동작은 앞 쇼트 안에서 끝내거나 전혀 다른 정보(손·얼굴·공간)를 보여 준다")
        run = []
        for c in cs:
            sh = head_line(c.get("prompt") or "", "SHOT") or ""
            cam = head_line(c.get("prompt") or "", "CAMERA") or ""
            flat = bool(FLAT_SHOT_RE.search(sh)) and not re.search(r"(?i)\b(low|high)[- ]angle|over[- ]the[- ]shoulder|dutch|top[- ]down|overhead", sh) \
                and re.search(r"(?i)static|locked", cam)
            run = run + [c] if flat else []
            if len(run) == 3:
                out.setdefault(c.get("code"), []).append(
                    f"S#{sc} 연출: 정면 눈높이 고정 쇼트가 3번 연속({', '.join(x.get('code', '')[-3:] for x in run)}) — 관계에 맞게 로우·하이 앵글, 오버숄더, 프레임 속 프레임 중 하나로 바꾼다")
    return out


def shots_lint(cuts):
    covers = {}
    for c in cuts:
        sh = shot_of(c) or (c.get("shot") if isinstance(c.get("shot"), dict) else {}) or {}
        if str(sh.get("role") or "") == "cover" and sh.get("over"):
            covers.setdefault(sh["over"], []).append(c.get("code"))
    out = {c.get("code"): shot_lint(c, covers) for c in cuts}
    for k, v in craft_lint(cuts).items():
        out.setdefault(k, []).extend(v)
    for k, v in match_lint(cuts).items():
        out.setdefault(k, []).extend(v)
    return out


# ---------------- 부드러운 연결(대표 기준 1순위, 2026-11-30)
SMOOTH_RULES = """[부드러운 연결 — 대표 기준 1순위(2026-11-30). 아래 [명감독 연출]·구도 섞기 규칙보다 우선한다]
대표: "화면이 부드럽게 넘어가는 것이 감독에게 가장 중요한 덕목이다. 화면을 보면서 이질감이 들지 않아야 한다."
1화 1·2씬(1.48.0)에서 실제로 나온 실수 — 다시 하지 않는다:
  - S#1 끝 린(H)은 고개를 왼쪽으로 돌려 시선이 바닥인데, '눈동자 매치컷'으로 이어진 S#2 첫 쇼트 린(A1)은 3/4 각도로 오른쪽 문을 봤다(맞춘 눈의 방향이 반대 → 튀는 컷).
  - S#3은 'S#2의 MCU에서 넘어온다'고 적혀 있었지만 다시 설계된 S#2는 넓은 화면으로 끝났다(앞 씬의 실제 마지막 화면이 아니라 옛 설계·대본만 보고 이어받기를 적음).
1) 매치컷(눈·손·형태·움직임을 맞춰 자르기): 다음 쇼트 첫 프레임은 앞 쇼트 마지막 프레임과, 맞추는 대상의 화면 위치·크기·향하는 방향(시선 좌우·위아래, 고개 각도)·움직임 방향이 같아야 한다.
   바뀌는 것은 인물 단계·시간·장소·색뿐. 대본이 방향을 다르게 적었어도 매치컷이면 앞 쇼트 끝에 맞춘다(시선을 옮기는 것은 매치 뒤, 그 쇼트 안에서 천천히).
   sheet.start_frame과 frame_first.prompt에 앞 쇼트 끝과 같은 자리·같은 방향을 구체적으로(화면의 어느 높이·왼쪽/오른쪽, 어느 쪽을 보는지) 적는다.
2) 씬 경계: 앞 씬의 '실제 마지막 화면'(덮는 쇼트가 끝을 덮으면 그 덮는 쇼트)과 다음 씬의 '실제 첫 화면'을 기준으로 이어받는다.
   transition_in은 앞 씬 실제 마지막 화면을, transition_out은 다음 씬 실제 첫 화면을 그대로 보고 적는다. 옛 설계·대본 설명을 베끼지 않는다.
   앞뒤 씬 쇼트가 주어지면(readonly) 그쪽은 바꾸지 않고 이쪽이 맞춘다.
3) 크기·각도 점프: 이어지는 두 쇼트가 두 단계 넘게 크게 바뀌면(로우앵글↔하이앵글, 와이드↔ECU, 뒤↔앞) 동작·시선·소리(J컷·L컷) 같은 연결 장치를 staging.connect에 반드시 적는다.
   장치가 없으면 한 단계만 바꾼다. 다양한 구도는 연결을 해치지 않는 범위 안에서만.
4) 같은 크기·같은 각도의 쇼트가 장소·인물만 바뀌어 바로 붙거나(점프컷처럼 보임), 씬 경계에서 넓은 화면 두 개가 연달아 오면 한쪽을 바꾼다.
5) 빛·색이 씬 경계에서 크게 바뀌면(회상·시간 이동) 그 이유를 transition에 적고, 소리를 먼저 넘기는 등으로 부드럽게 한다.
"""
MATCH_RE = re.compile(r"(?i)매치|match(?:ed|es|ing)?[- ]?cut|eye[- ]?line[- ]?match|eye[- ]?match|graphic match")
GAZE_RE = re.compile(r"(?i)시선|고개|바라|쳐다|보며|보다|본다|향|gaz\w*|look\w*|fac(?:e|es|ing)\b|turn\w*|head")
BODY_SIDE_RE = re.compile(r"(?i)\b(?:left|right)[- ](?:hand|wrist|arm|shoulder|foot|leg|cheek|ear|eye|knee|elbow)s?\b|"
                          r"(?:왼|오른)(?:쪽)?\s?(?:손\S*|팔\S*|어깨|다리|발|뺨|귀|무릎|팔꿈치)|(?:light|lit|빛|조명|역광|lamp|window|창)\S*\s+(?:from\s+)?(?:screen[- ])?(?:left|right|왼쪽|오른쪽)")


def gaze_dir(text):
    """글에서 시선·고개가 향하는 방향(L 왼쪽 / R 오른쪽)을 뽑는다. 둘 다 나오거나 없으면 빈 집합(판단하지 않음)."""
    t = BODY_SIDE_RE.sub(" ", str(text or ""))
    s = set()
    for m in GAZE_RE.finditer(t):
        w = t[max(0, m.start() - 16): m.end() + 40]
        if re.search(r"(?i)왼쪽|왼편|\bleft\b", w):
            s.add("L")
        if re.search(r"(?i)오른쪽|오른편|\bright\b", w):
            s.add("R")
    return s if len(s) == 1 else set()


def _sheet_of(c):
    for k in ("sheet", "shot_sheet"):
        if isinstance(c.get(k), dict):
            return c[k]
    return {}


def _ff(c):
    return (c.get("frame_first") or {}).get("prompt") if isinstance(c.get("frame_first"), dict) else ""


def final_visible(cs):
    """씬의 실제 마지막 화면: 마지막 주 화면, 단 그 끝까지 덮는 쇼트가 있으면 그 덮는 쇼트."""
    cs = sorted(cs, key=lambda c: inum(c.get("cut_no") or 0))
    mains = [c for c in cs if str((shot_of(c) or {}).get("role") or "main") != "cover"]
    if not mains:
        return cs[-1] if cs else None
    m, best = mains[-1], mains[-1]
    for c in cs:
        sh = shot_of(c) or {}
        if str(sh.get("role") or "") == "cover" and sh.get("over") == m.get("code"):
            try:
                if float(sh.get("at") or 0) + float(sh.get("len") or 0) >= float(m.get("seconds") or 0) - 0.35:
                    best = c
            except (TypeError, ValueError):
                pass
    return best


def first_visible(cs):
    cs = sorted(cs, key=lambda c: inum(c.get("cut_no") or 0))
    return next((c for c in cs if str((shot_of(c) or {}).get("role") or "main") != "cover"), cs[0] if cs else None)


def match_lint(cuts):
    """자동 검사(부드러운 연결): 매치컷인데 앞 쇼트 끝과 이 쇼트 시작의 시선·고개 방향이 반대 / 씬 경계의 넓은 화면 연달아."""
    out = {}
    by = {}
    for c in cuts:
        by.setdefault(inum(c.get("scene_no") or 0), []).append(c)
    pairs = []
    nos = sorted(by)
    for i, n in enumerate(nos):
        cs = sorted(by[n], key=lambda c: inum(c.get("cut_no") or 0))
        pairs += [(a, b, False) for a, b in zip(cs, cs[1:])]
        if i + 1 < len(nos):
            a, b = final_visible(cs), first_visible(by[nos[i + 1]])
            if a and b:
                pairs.append((a, b, True))
    sp = {}
    for c in cuts:
        if isinstance(c.get("scene_plan"), dict) and c["scene_plan"]:
            sp.setdefault(inum(c.get("scene_no") or 0), c["scene_plan"])
    for a, b, edge in pairs:
        pa, pb = sp.get(inum(a.get("scene_no") or 0)) or {}, sp.get(inum(b.get("scene_no") or 0)) or {}
        link = " ".join(str(x or "") for x in ((a.get("staging") or {}).get("connect"), (b.get("staging") or {}).get("connect"),
                                               _sheet_of(b).get("continuity"), _sheet_of(b).get("start_frame"), head_line(b.get("prompt") or "", "CONTINUITY"),
                                               pa.get("transition_out") if edge else "", pb.get("transition_in") if edge else ""))
        if MATCH_RE.search(link):
            ga = gaze_dir(_sheet_of(a).get("end_frame") or head_line(a.get("prompt") or "", "CONTINUITY") or "")
            gb = gaze_dir(" ".join([_sheet_of(b).get("start_frame") or "", _ff(b) or ""]))
            if ga and gb and ga != gb:
                name = lambda g: "왼쪽" if "L" in g else "오른쪽"
                out.setdefault(b.get("code"), []).append(
                    f"[확인] 매치컷 방향: 앞 {a.get('code')} 끝은 {name(ga)}을 보는데 이 쇼트 시작은 {name(gb)}을 본다 — "
                    "맞추는 대상의 화면 위치·크기·시선/고개 방향을 앞 쇼트 끝과 같게(방향 전환은 이 쇼트 안에서 천천히)")
        if edge:
            ka, kb = str((shot_of(a) or {}).get("kind") or ""), str((shot_of(b) or {}).get("kind") or "")
            if "넓은" in ka and "넓은" in kb:
                out.setdefault(b.get("code"), []).append(
                    f"[확인] 씬 경계에 넓은 화면이 연달아 옴({a.get('code')} → {b.get('code')}) — 한쪽 크기를 바꾸거나 이어 주는 장치(같은 문·같은 방향)를 분명히")
    return out


def as_readonly(c, plan, edge):
    return {**c, "sheet": _sheet_of(c), "scene_plan": plan or {}, "readonly": True, "edge": edge,
            "locked": c.get("status") not in ("designed", "failed", "hold"), "generated": bool(c.get("best_take_id"))}


def scene_edges(ep, nos, skip=()):
    """설계·수정하는 씬들(nos) 바로 앞 씬의 실제 마지막 화면과 바로 뒤 씬의 실제 첫 화면(이미 저장된 쇼트).
    앞뒤 씬이 같은 일에서 함께 설계되는 중(skip)이면 넣지 않는다(그 경계는 함께 보는 연결 점검이 맞춘다)."""
    nos = {inum(n) for n in nos if inum(n)}
    if not nos:
        return {}
    try:
        allc = [c for c in rpc("agent_list_cuts", p_token=TOKEN, p_episode=ep) or [] if c.get("status") != "cancelled"]
        plans = {inum(x.get("scene_no") or 0): x.get("plan") or {} for x in rpc("agent_scene_plans", p_token=TOKEN, p_episode=ep) or []}
    except Exception as ex:
        log(f"앞뒤 씬 쇼트 불러오기 실패(연결은 이 씬 안에서만 봄): {ex}")
        return {}
    skip = {inum(n) for n in skip}
    by = {}
    for c in allc:
        by.setdefault(inum(c.get("scene_no") or 0), []).append(c)
    lo, hi = min(nos), max(nos)
    pn = max((n for n in by if n < lo), default=None)
    nn = min((n for n in by if n > hi), default=None)

    norm = lambda c, n, edge: as_readonly(c, plans.get(n) or {}, edge)
    out = {}
    if pn is not None and pn not in skip and pn not in nos:
        cs = sorted(by[pn], key=lambda c: inum(c.get("cut_no") or 0))
        fv = final_visible(cs)
        tail = [c for c in cs[-3:] if c is not fv] + [fv]
        out["prev"] = {"scene_no": pn, "plan": plans.get(pn) or {}, "final": norm(fv, pn, "앞 씬 실제 마지막 화면"),
                       "shots": sorted([norm(c, pn, "앞 씬 실제 마지막 화면" if c is fv else "앞 씬 끝부분") for c in tail], key=lambda c: inum(c.get("cut_no") or 0))}
    if nn is not None and nn not in skip and nn not in nos:
        cs = sorted(by[nn], key=lambda c: inum(c.get("cut_no") or 0))
        fv = first_visible(cs)
        out["next"] = {"scene_no": nn, "plan": plans.get(nn) or {}, "first": norm(fv, nn, "다음 씬 실제 첫 화면"),
                       "shots": [norm(c, nn, "다음 씬 실제 첫 화면" if c is fv else "다음 씬 앞부분") for c in cs[:2]]}
    return out


def edge_brief(c):
    sh = shot_of(c) or {}
    st = c.get("staging") if isinstance(c.get("staging"), dict) else {}
    return {"code": c.get("code"), "종류": sh.get("kind"), "역할": sh.get("role"), "초": c.get("seconds"), "summary": c.get("summary"),
            "구도": st.get("composition"), "연결": st.get("connect"), "시작 프레임": _sheet_of(c).get("start_frame"), "끝 프레임": _sheet_of(c).get("end_frame"),
            "첫 장면 사진": _ff(c), "CONTINUITY": head_line(c.get("prompt") or "", "CONTINUITY"),
            "상태": "영상 있음·바꾸지 않음" if c.get("generated") else ("생성 승인됨·바꾸지 않음" if c.get("locked") else "설계만 됨")}


def edges_text(ed):
    if not ed:
        return ""
    parts = []
    if ed.get("prev"):
        p = ed["prev"]
        parts.append(f"[앞 씬 S#{p['scene_no']}의 실제 마지막 화면 — 이 씬 첫 쇼트는 여기서 이어받는다(대본 설명·옛 설계보다 이것이 기준). 바꾸지 말 것]\n"
                     + json.dumps(edge_brief(p["final"]), ensure_ascii=False) + f"\n앞 씬 transition_out: {(p['plan'] or {}).get('transition_out') or '-'}")
    if ed.get("next"):
        n = ed["next"]
        parts.append(f"[다음 씬 S#{n['scene_no']}의 실제 첫 화면 — 이 씬 마지막 화면이 여기로 넘어간다. 바꾸지 말 것]\n"
                     + json.dumps(edge_brief(n["first"]), ensure_ascii=False) + f"\n다음 씬 transition_in: {(n['plan'] or {}).get('transition_in') or '-'}")
    return "\n\n".join(parts)


def request_remake(ep, cut, source, reason, fix, kind="continuity"):
    """이미 만든(또는 승인된) 영상을 다시 만들어야 할 때: 스스로 만들지 않고 대표에게 승인 요청(홈·제작·편집·지시 탭 + 알림)."""
    try:
        rid = rpc("agent_request_remake", p_token=TOKEN, p={"episode_id": ep, "cut_id": cut.get("id"), "scene_no": cut.get("scene_no"), "code": cut.get("code"),
                                                           "source": source, "kind": kind, "reason": str(reason or "")[:1200], "fix": str(fix or reason or "")[:1800],
                                                           "est_usd": cut.get("est_usd")})
        log(f"{cut.get('code')} 재제작 승인 요청 올림({source}): {str(reason or '')[:120]}")
        return rid
    except Exception as ex:
        log(f"재제작 승인 요청 실패({cut.get('code')}): {ex}")
        return None


SHOT_CHECK = """

[이번 일 — 연결·제작 가능성 점검(영상을 만들기 전 마지막 단계, 늘 한다)]
아래는 이 화의 쇼트를 처음부터 순서대로 늘어놓은 것이다(앞뒤 씬 경계 포함). 쇼트마다 대본·앞 쇼트·뒤 쇼트와 맞춰 보고, 문제가 있는 쇼트만 고쳐서 돌려준다.
lint(자동 검사)가 적힌 쇼트는 반드시 고친다.
1) 대본 ↔ 쇼트: 대본의 행동·대사가 빠지거나, 대본에 없는 행동이 사실처럼 들어가지 않았나(대사 글자는 바꾸지 않는다).
2) 앞 쇼트 끝 ↔ 이 쇼트 시작: 손에 든 물건(들고 있음·놓여 있음·어느 손), 자세(앉음·섬), 화면 좌우 위치, 시선 방향, 의상·소품, 빛 방향이 이어지는가.
   앞 쇼트의 sheet.end_frame과 이 쇼트의 frame_first·HANDS·CONTINUITY가 같아야 한다.
3) 사진 ↔ 프롬프트: frame_first.prompt와 프롬프트 FRAME의 인원수·인물·위치·자세·손에 든 것이 같은가.
4) 할 수 있는 동작인가: 한 손에 한 가지 일, 한 쇼트에 동작 하나, 물건 상태는 쇼트 안에서 많아야 한 번 바뀜(바뀌기 전 상태가 첫 장면), 역광 실루엣 겹침 없음.
5) 인물 중복 위험: 화면 밖 인물의 이름·묘사가 CHARACTERS·SETTING·frame_first에 없는가(있으면 모델이 그 인물을 하나 더 그린다).
6) 프롬프트에 화면에 안 보이는 장소·인물 묘사가 없는가, 길이(주 화면 1,300자·덮는 쇼트 1,000자 이하), ACTION이 시간 구간으로 쪼개지지 않았나.
7) 연출(명감독 연출): 씬 plan의 vision·motif·light·open_image·close_image가 실제 쇼트에 드러나는가. 쇼트마다 sheet.purpose(왜 이 크기·각도·순간인가)가 있는가.
   밋밋한 쇼트(정면 눈높이 고정·평평한 빛·전경 없음이 이어짐)는 구도·각도·렌즈·전경 사물·광원으로 고친다 — 동작·인원·대사·길이는 그대로.
   전경·빛을 바꾸면 frame_first.prompt도 같게 고친다.
8) 부드러운 연결(대표 기준 1순위 — 7)보다 우선): 매치컷이면 맞추는 대상의 화면 위치·크기·시선/고개 방향이 앞 쇼트 끝과 같은가.
   씬 경계에서 scene_plan의 transition_in·transition_out이 앞뒤 씬의 실제 마지막·첫 화면(아래 목록의 실제 쇼트)과 맞는가 — 틀리면 plans로 고친다.
   크기·각도가 두 단계 넘게 바뀌는 곳에 연결 장치(동작·시선·소리)가 있는가. 이질감이 들 곳은 이쪽 쇼트를 고친다.
lint 중 '[확인]'으로 시작하는 것은 실제로 그런지 보고, 맞으면 고친다(아니면 issues에 '확인함: 문제 없음'이라고 적지 않고 그냥 둔다).
readonly=true 쇼트는 앞뒤 씬에 이미 정해진 쇼트다(바꾸지 않는다) — 이쪽 쇼트가 맞춘다. 그래도 readonly 쇼트를 바꿔야만 이어지면
 그 쇼트는 {"scene_no", "cut_no", "boundary_only": true, "issues": ["무엇이 왜 이질적인지"], "fix_for_director": "무엇에 맞춰 어떻게 고칠지"}로만 준다(prompt 없이).
고칠 때: prompt·prompt_ko·frame_first.prompt·sheet_patch(start_frame·end_frame·continuity)·staging을 함께 맞춘다.
바꾸지 않는 것: 대사 글자, 쇼트 수, 순서, seconds, shot(role·over·at·len), reference_names.
답: 고친 쇼트만 <json>{"cuts": [{"scene_no": 1, "cut_no": 2, "issues": ["찾은 문제(한국어)"], "prompt": "영어 전체", "prompt_ko": "한국어판 전체",
 "frame_first": {"prompt": "첫 장면 사진 영어 2~4문장"}, "sheet_patch": {"start_frame": "", "end_frame": "", "continuity": ""},
 "staging": {"composition": "", "connect": ""}}],
 "plans": [{"scene_no": 2, "transition_in": "앞 씬 실제 마지막 화면 기준으로 고친 문장", "transition_out": ""}]}</json>
 — plans는 고칠 씬만(빈 칸은 그대로 둠). 고칠 게 없으면 {"cuts": [], "plans": []}."""
READONLY_NOTE = """

[앞뒤 씬(readonly) — 부드러운 연결]
목록에 readonly=true로 들어 있는 쇼트는 앞뒤 씬에 이미 정해진 쇼트다. 바꾸지 말고, 이쪽 씬의 첫·마지막 쇼트와 scene_plan의 transition이 그 실제 화면에서 이어지게 고친다.
그래도 readonly 쇼트를 바꿔야만 이어지면 그 쇼트는 {"scene_no", "cut_no", "boundary_only": true, "issues": [...], "fix_for_director": "..."}로만 준다(prompt 없이).
씬 연출 계획의 transition이 실제 화면과 다르면 답에 "plans": [{"scene_no": n, "transition_in": "", "transition_out": ""}]로 고칠 문장만 준다."""


def continuity_pass(ctx, ep, epno, cuts, all_sc, dmodel, batch=False, edges=None):
    """기본 단계(감수 설정과 상관없이 항상): 화 처음부터 끝까지 컷을 순서대로 이어 보며
    ① 컷과 컷(씬과 씬 경계 포함)이 자연스럽게 이어지게 시작·끝 자세·시선·동선·카메라를 맞추고
    ② 프롬프트 머리말(SHOT·CAMERA·FRAME·LIGHT·CHARACTERS·BODY·HANDS·ACTION·CONTINUITY)을 빠짐없이 자세히 채운다(손·발·몸 방향, 줌·무빙).
    대사·컷 수·길이는 바꾸지 않는다. 고친 컷만 돌려받는다."""
    own = sorted(cuts, key=lambda c: (inum(c.get("scene_no") or 0), inum(c.get("cut_no") or 0)))
    if not own:
        return 0
    # 부드러운 연결: 앞 씬 끝부분·다음 씬 앞부분의 실제 쇼트를 readonly로 함께 놓고 본다(경계를 이쪽이 맞춘다)
    edges = edges or {}
    ro_prev = (edges.get("prev") or {}).get("shots") or []
    ro_next = (edges.get("next") or {}).get("shots") or []
    order = sorted(ro_prev + own + ro_next + list(edges.get("locked") or []), key=lambda c: (inum(c.get("scene_no") or 0), inum(c.get("cut_no") or 0)))
    shotm = shot_mode(ctx, ep)
    lint = shots_lint(order) if shotm else match_lint(order)
    system = director_system(ctx) + SHOT_CHECK if shotm else director_system(ctx) + """

[이번 일 — 연결·디테일 다듬기(컷 설계의 기본 마지막 단계)]
아래는 이 화의 컷을 처음부터 순서대로 늘어놓은 것이다(앞뒤 씬 경계 포함). 각 컷을 앞 컷·뒤 컷과 이어서 본다.
- 연결: 컷 시작 자세·위치·시선·손에 든 물건·카메라 위치가 앞 컷 끝과 이어지게. 씬이 바뀌는 곳은 scene_plan의 transition(소리 먼저·동작 이어 붙이기 등)으로 부드럽게.
  같은 씬 안 컷은 continue_prev=true가 기본. staging.connect와 프롬프트 CONTINUITY 줄을 꼭 채운다.
- 디테일: 모든 컷의 영어 프롬프트에 SHOT, CAMERA(무빙·줌의 종류·방향·속도·구간), FRAME, LIGHT, CHARACTERS, BODY(가슴·골반·다리·발 방향을 같게, 무게중심·발 위치),
  HANDS(왼손·오른손 따로), ACTION 구간별(손·발·몸 움직임), DIALOGUE(대사 있으면), CONTINUITY 줄이 있어야 한다. 빠진 줄은 채우고, 막연한 줄은 구체적으로.
- 바꾸지 않는 것: 대사 글자, 컷 수, 컷 순서, seconds, reference_names, 장면의 뜻.
- 덮는 쇼트(shot.role "cover", 4초·무대사)는 짧게 둔다: 빠진 머리말만 한 문장으로 채우고, 영어 prompt 1,200자를 넘기지 않는다. 고칠 게 없으면 돌려주지 않는다.
- prompt를 고쳤으면 prompt_ko도 같은 내용으로 고친다.
답: 고친 컷만 <json>{"cuts": [{"scene_no": 1, "cut_no": 2, "prompt": "영어 전체", "prompt_ko": "한국어판 전체", "continue_prev": true,
 "staging": {"composition": "", "lighting": "", "blocking": "", "connect": ""}}]}</json>"""
    system += READONLY_NOTE
    plan_fix = {}

    def view(c):
        v = {k: c.get(k) for k in ("scene_no", "cut_no", "code", "seconds", "summary", "dialogue", "emotion", "camera", "staging", "continue_prev", "prompt", "scene_plan", "shot") if c.get(k) is not None}
        if c.get("readonly"):
            v.update({"readonly": True, "edge": c.get("edge"), "상태": edge_brief(c)["상태"]})
        if not shotm and lint.get(c.get("code")):
            v["lint"] = lint[c.get("code")]
        if shotm:
            sh = c.get("sheet") if isinstance(c.get("sheet"), dict) else {}
            v["frame_first"] = (c.get("frame_first") or {}).get("prompt") if isinstance(c.get("frame_first"), dict) else None
            v["sheet"] = {k: sh.get(k) for k in ("script_facts", "start_frame", "end_frame", "continuity", "action") if sh.get(k)}
            if lint.get(c.get("code")):
                v["lint"] = lint[c.get("code")]
        return v
    win, changed = 5, 0
    starts = [i0 for i0 in range(0, len(order), win - 1) if not (i0 and len(order[i0:i0 + win]) < 2)]

    def ask_text(i0, attempt=0):
        part = order[i0:i0 + win]
        scs = {inum(c.get("scene_no") or 0) for c in part}
        src = "\n\n".join(b for n, _, b in all_sc if n in scs)
        return (f"{epno}화 컷 {i0 + 1}~{i0 + len(part)}번째(순서대로)\n" + json.dumps([view(c) for c in part], ensure_ascii=False)
                + f"\n\n[대본(이 컷들의 씬)]\n{src[:20000]}" + ("\n\n[중요] 설명 없이 <json>{\"cuts\": [...]}</json> 하나만." if attempt else ""))

    def read(text):
        d = safe_json(text)
        for pl in d.get("plans") or [] if isinstance(d.get("plans"), list) else []:
            if isinstance(pl, dict) and inum(pl.get("scene_no") or 0):
                patch = {k: str(pl[k]).strip() for k in ("transition_in", "transition_out") if str(pl.get(k) or "").strip()}
                if patch:
                    plan_fix.setdefault(inum(pl["scene_no"]), {}).update(patch)
        if isinstance(d.get("cuts"), list):
            return {(inum(x.get("scene_no") or 0), inum(x.get("cut_no") or 0)): x for x in d["cuts"]
                    if isinstance(x, dict) and (x.get("prompt") or (x.get("boundary_only") and x.get("issues")))}
        return None

    def do(i0):
        part = order[i0:i0 + win]
        for attempt in range(2):
            text, _ = claude(dmodel, system, ask_text(i0, attempt), max_tokens=64000, stage="cut_card", episode_id=ep,
                             note=f"감독 연결·디테일 다듬기 {i0 + 1}~{i0 + len(part)}")
            r = read(text)
            if r is not None:
                return r
        return {}
    got = {}
    if batch and starts:   # Batch로(반값). 받지 못한 구간만 바로 다시
        res = batch_step("_batch_cont", [(f"c{i0}", claude_body(dmodel, system, ask_text(i0), 64000)) for i0 in starts],
                         f"감독 {epno}화 컷 {len(order)}개 연결·디테일 다듬기")
        for i0 in starts:
            r = res.get(f"c{i0}") or {"type": "missing"}
            if r.get("type") == "succeeded":
                text, _ = claude_done(dmodel, r.get("message") or {}, stage="cut_card", episode_id=ep,
                                      note=f"감독 연결·디테일 다듬기 {i0 + 1}~{i0 + len(order[i0:i0 + win])}", batch=True)
                x = read(text)
                if x is not None:
                    got[i0] = x
            else:
                log(f"연결·디테일 다듬기 {i0 + 1}번째부터: Batch에서 답을 받지 못함({batch_error(r)}) → 바로 다시")
    redo = [i0 for i0 in starts if i0 not in got]
    if redo:
        progress(f"감독이 {epno}화 컷 {len(order)}개를 처음부터 끝까지 이어 보며 연결·손발·몸·카메라 무빙을 다듬는 중")
        for i0, r in zip(redo, parallel([(lambda i0=i0: do(i0)) for i0 in redo], workers=min(4, len(redo)))):
            if isinstance(r, (TaskLost, Retry)):
                raise r
            got[i0] = r
    edge_asks = {}
    for i0 in starts:
        r = got.get(i0)
        if isinstance(r, Exception) or not r:
            continue
        for c in order:
            k = (inum(c.get("scene_no") or 0), inum(c.get("cut_no") or 0))
            x = r.get(k)
            if not x:
                continue
            if c.get("readonly"):   # 앞뒤 씬의 정해진 쇼트: 여기서 바꾸지 않고, 바꿔야 할 이유만 모은다
                if x.get("issues"):
                    edge_asks[c.get("code")] = (c, x)
                continue
            if not x.get("prompt"):
                continue
            c["prompt"] = x["prompt"]
            if x.get("prompt_ko"):
                c["prompt_ko"] = x["prompt_ko"]
            if isinstance(x.get("frame_first"), dict) and x["frame_first"].get("prompt"):
                c["frame_first"] = {**(c.get("frame_first") if isinstance(c.get("frame_first"), dict) else {}), "prompt": x["frame_first"]["prompt"]}
            if isinstance(x.get("sheet_patch"), dict) and isinstance(c.get("sheet"), dict):
                c["sheet"] = {**c["sheet"], **{kk: v for kk, v in x["sheet_patch"].items() if v}}
            if x.get("issues"):
                c["shot_check"] = [str(i)[:200] for i in x["issues"]][:6]
            if isinstance(x.get("staging"), dict):
                c["staging"] = {**(c.get("staging") or {}), **{kk: v for kk, v in x["staging"].items() if v}}
            if "continue_prev" in x:
                c["continue_prev"] = bool(x["continue_prev"])
            changed += 1
    # 씬 연출 계획의 이어받기 문장: 이 일에서 설계한 씬은 첫 컷의 scene_plan에, 앞뒤 씬은 저장된 계획에 바로 고친다
    own_nos = {inum(c.get("scene_no") or 0) for c in own}
    for sn, patch in plan_fix.items():
        if sn in own_nos:
            fc = next((c for c in own if inum(c.get("scene_no") or 0) == sn and isinstance(c.get("scene_plan"), dict)), None)
            if fc:
                fc["scene_plan"] = {**fc["scene_plan"], **patch}
            else:
                try:
                    rpc("agent_set_scene_plan", p_token=TOKEN, p_episode=ep, p_scene=sn, p_plan=patch)
                except Exception as ex:
                    log(f"S#{sn} 씬 계획 이어받기 고치기 실패: {ex}")
        else:
            try:
                rpc("agent_set_scene_plan", p_token=TOKEN, p_episode=ep, p_scene=sn, p_plan=patch)
                log(f"S#{sn}(앞뒤 씬) 이어받기 문장을 실제 화면에 맞게 고침: " + " / ".join(f"{k} {v[:60]}" for k, v in patch.items()))
            except Exception as ex:
                log(f"S#{sn} 씬 계획 이어받기 고치기 실패: {ex}")
    # 앞뒤 씬의 정해진 쇼트를 바꿔야만 이어지는 곳: 영상이 있거나 승인된 쇼트는 대표 승인 요청, 설계만 된 쇼트는 감독이 그 쇼트만 고친다(영상 비용 없음)
    for code, (c, x) in edge_asks.items():
        why = "; ".join(str(i) for i in x.get("issues") or [])[:600]
        fix = str(x.get("fix_for_director") or why)[:1200]
        if c.get("locked"):
            request_remake(ep, c, "연결 점검(감독)", f"앞뒤 씬과 이어 볼 때 이질감: {why}", fix)
        else:
            try:
                rpc("agent_update_cut", p_token=TOKEN, p_id=c["id"], p={"fix_request": "[연결 점검 — 맞닿은 씬과 이어지게] " + fix})
                rpc("agent_add_task", p_token=TOKEN, p={"kind": "director", "episode_id": ep, "scene_no": c.get("scene_no"), "cut_id": c["id"],
                                                       "payload": {"cut_id": c["id"], "edge_fix": True}})
                log(f"{code}(맞닿은 씬, 설계만 됨) → 감독이 이어지게 고침: {why[:120]}")
            except Exception as ex:
                log(f"{code} 맞닿은 씬 고치기 맡기기 실패: {ex}")
    order = own
    if shotm:
        left = {k: v for k, v in shots_lint(sorted(ro_prev + own + ro_next + list(edges.get("locked") or []), key=lambda c: (inum(c.get("scene_no") or 0), inum(c.get("cut_no") or 0)))).items()
                if v and k in {c.get("code") for c in own}}
        for c in order:
            if left.get(c.get("code")):
                c["shot_lint"] = left[c.get("code")]
        log(f"연결·제작 가능성 점검: 처음 자동 검사 {sum(1 for v in lint.values() if v)}쇼트 → 고친 뒤 {len(left)}쇼트 남음"
            + (": " + "; ".join(f"{k} {v[0]}" for k, v in list(left.items())[:5]) if left else ""))
    else:
        miss = [f"{c.get('code')}: {', '.join(missing_heads(c.get('prompt')))}" for c in order if missing_heads(c.get("prompt"))]
        if miss:
            log(f"프롬프트 머리말이 아직 빠진 컷 {len(miss)}개: " + "; ".join(miss[:6]))
    return changed


def attach_scene_plans(cuts, scenes):
    """감독이 준 씬 연출 계획을 그 씬 첫 컷에 붙여 저장(agent_save_cuts가 scene_packages.plan으로 옮김)."""
    plans = {inum(s.get("scene_no") or 0): s.get("plan") for s in (scenes or []) if isinstance(s, dict) and isinstance(s.get("plan"), dict)}
    seen = set()
    for c in sorted(cuts, key=lambda x: (inum(x.get("scene_no") or 0), inum(x.get("cut_no") or 0))):
        k = inum(c.get("scene_no") or 0)
        if k in plans and k not in seen:
            c["scene_plan"] = plans[k]
            seen.add(k)


def tidy_prompt(prompt):
    """프롬프트 꼼꼼함 보강: 신체 규칙(손·팔·다리 개수, 몸통·다리 방향 일치) 줄을 늘 최신 문장 하나로 맞춘다. 소리 규칙 문장은 맨 끝에 둔다."""
    p = (prompt or "").strip()
    if not p:
        return p
    tail = "No background music, no score. Dialogue and natural ambient sound only."
    has_tail = tail in p
    lines = [ln for ln in p.replace(tail, "").splitlines() if not re.match(r"^\s*ANATOMY\s*:", ln, re.I)]
    body = "\n".join(lines).rstrip()
    return f"{body}\n{ANATOMY_LINE}" + (f"\n{tail}" if has_tail else "")


def ko_from_prompt(prompt):
    """영어 프롬프트 → 대표가 읽고 고칠 한국어판(머리말은 영어 그대로, 내용은 빠짐없이)."""
    txt, _ = claude("claude-sonnet-5-5", "너는 영상 프롬프트 번역가다. 영어 영상 생성 프롬프트를 한국어로 옮긴다. "
                    "줄 머리말(SHOT: FRAME: LIGHT: CHARACTERS: HANDS: ACTION 0-3s: DIALOGUE: CONTINUITY: ANATOMY: 등)은 영어 그대로 두고 내용만 자연스러운 한국어로. "
                    "빼거나 보태지 않는다. 따옴표 안 한국어 대사는 그대로. 답은 한국어판 본문만.", prompt, max_tokens=4000, stage="other", note="한글 프롬프트")
    return re.sub(r"^```\w*\n?|\n?```$", "", (txt or "").strip())


def prompt_ko_task(t, cut, ctx):
    """mode ko: 한국어판만 만든다. mode from_ko: 대표가 고친 한국어판을 영어 프롬프트에 그대로 반영."""
    p = t.get("payload") or {}
    cid = cut["id"]
    if p.get("mode") == "ko":
        progress(f"{cut.get('code')} 한글 프롬프트 만드는 중")
        ko = ko_from_prompt(cut.get("prompt") or "")
        rpc("agent_update_cut", p_token=TOKEN, p_id=cid, p={"prompt_ko": ko})
        return f"{cut.get('code')} 한글 프롬프트 만듦"
    new_ko = (p.get("ko") or "").strip()
    if not new_ko:
        raise RuntimeError("반영할 한글 프롬프트가 비어 있습니다")
    progress(f"감독이 {cut.get('code')} 대표가 고친 한글 프롬프트를 영어 프롬프트에 반영하는 중")
    dmodel = setting(ctx, "generation", "claude_detailer", "claude-sonnet-5-5")
    system = (guide(ctx, "감독") or "너는 실사 AI 드라마 감독이다.") + """

[이번 일] 대표가 한국어판 프롬프트를 직접 고쳤다. 고친 한국어판이 기준이다(대표 지시 — 최우선).
- 영어 프롬프트를 고친 한국어판과 같은 내용이 되게 다시 쓴다. 대표가 바꾼 곳은 빠짐없이 반영하고, 바꾸지 않은 곳은 지금 영어 표현을 그대로 둔다.
- 줄 머리말(SHOT: FRAME: …)은 영어 그대로. 따옴표 안 한국어 대사는 글자 그대로. 인물 고정 묘사는 대표가 바꾸지 않았다면 지금 영어 그대로.
- 답: <json>{"prompt": "영어 프롬프트 전체", "prompt_ko": "(대표 추가 지시가 있을 때만) 그 지시까지 반영한 한국어판 전체", "summary": "무엇을 바꿨는지 한 줄(한국어)"}</json>"""
    user = f"[지금 영어 프롬프트]\n{cut.get('prompt') or ''}\n\n[고치기 전 한국어판]\n{cut.get('prompt_ko') or p.get('old_ko') or '(없음)'}\n\n[대표가 고친 한국어판 — 기준]\n{new_ko}"
    if (p.get("note") or "").strip():
        user += f"\n\n[대표 추가 지시 — 최우선. 한국어판과 영어 프롬프트 모두에 반영하고, 반영한 한국어판을 prompt_ko로도 준다]\n{p['note'].strip()}"
    r = {}
    for attempt in range(2):
        text, _ = claude(dmodel, system, user + ("" if not attempt else "\n\n[중요] 설명 없이 <json>{\"prompt\": \"...\", \"summary\": \"...\"}</json> 하나만."),
                         max_tokens=24000, stage="cut_card", episode_id=cut.get("episode_id"), scene_no=cut.get("scene_no"),
                         cut_code=cut.get("code"), note="한글 프롬프트 반영" + (" (다시)" if attempt else ""))
        r = safe_json(text)
        if r.get("prompt"):
            break
    if not r.get("prompt"):
        raise RuntimeError("감독이 영어 프롬프트를 만들지 못했습니다 — " + ("답이 길이 제한에 잘림" if CURRENT.get("last_stop") == "max_tokens" else "답 형식(JSON)이 깨짐") + " (두 번 시도)")
    then_gen = bool(p.get("then_generate")) or owner_approved(cid)
    rpc("agent_update_cut", p_token=TOKEN, p_id=cid, p={"prompt": tidy_prompt(r["prompt"]), "prompt_ko": (r.get("prompt_ko") or "").strip() or new_ko, "clear_fix": True,
                                                         "status": "approved" if then_gen else "designed",
                                                         "director_note": "대표가 한글 프롬프트를 직접 고침: " + (r.get("summary") or "")[:200]})
    notify(f"{cut.get('code')} 한글 프롬프트 반영", (r.get("summary") or "영어 프롬프트를 고친 한국어판에 맞췄습니다")[:300])
    return f"{cut.get('code')} 한글 프롬프트 반영: {(r.get('summary') or '')[:120]}"


def director_system(ctx):
    asp = setting(ctx, "generation", "aspect_ratio", "9:16")
    sysp = (guide(ctx, "감독") or "너는 실사 AI 드라마 감독이다.") + f"""

[시리즈 바이블 — 고정 묘사는 프롬프트에 그대로 옮긴다]
{bible_text(ctx)}

[감독 교훈 — 지난 감수에서 배운 것, 먼저 적용]
{lessons_text(ctx, 30, "감독")}

{SMOOTH_RULES}
{VIDEO_GRAMMAR}

[컷 설계 규칙]
- 씬 번호는 대본에 나온 순서대로 1부터. 컷은 4~15초. 대사는 한 글자도 바꾸지 않는다.
- 표정은 2~3초마다 바뀌도록 expression_beats를 컷 길이 전체에 빈틈없이 적는다.
- 프롬프트: 인물 고정 묘사(바이블), 의상, 장소, 조명, 카메라, 시간대별 동작·표정(0-3s, 3-5s …), 대사(화자와 한국어 원문, 톤).
- 목소리는 Seedance가 영상과 함께 만든다(대표 결정): 프롬프트의 대사마다 화자의 목소리를 영어로 적는다 — 기본은 "young adult in their early-to-mid 20s, soft gentle natural human voice, natural Korean delivery, sentence endings softly trailing off" + 이 대사의 감정 변화(작게 떨리며 시작 → 끝에서 커짐 등). 같은 인물은 모든 컷에서 같은 목소리 문장을 쓴다.
- 소리: 대사와 현장음만. 배경음악은 넣지 않는다 → 프롬프트 끝에 "No background music, no score. Dialogue and natural ambient sound only." 를 반드시 붙인다(편집에서 음악을 따로 깐다).
- 화면 비율 {asp}. 자막·글자를 화면에 넣지 않는다(화면 글자가 대본에 있으면 summary에만 적는다).
- 인물 모습 단계: 대본 컷에 '린(A1)'처럼 단계가 적혀 있으면, 그 인물은 바이블의 모습 단계 항목(★모습 단계: 린의 'A1' 단계)을 쓴다 — reference_names에 그 단계 항목 이름(예: "린 A1")을 넣고, CHARACTERS에는 그 단계의 얼굴·체형·머리·의상 묘사를 옮긴다.
  한 컷에 같은 인물의 단계를 둘 이상 섞지 않는다. 단계 표기가 없는 컷은 같은 씬의 앞뒤 컷·화의 흐름(수술 전후·잠옷·무대 등)에 맞는 단계를 고르고, 같은 씬 안에서는 단계를 바꾸지 않는다.
  단계 항목이 바이블에 없으면 원래 인물 항목을 쓰고 대본의 단계 설명(의상·머리)을 CHARACTERS에 적는다. 단계는 겉모습만이다 — 감정·무드는 표정·연기(expression_beats)로 표현한다.
- reference_names에는 이 컷 화면에 나오는 바이블 항목 이름을 바이블 표기 그대로(괄호·수식어 붙이지 말 것): 인물 최대 3, 장소 또는 배경 최대 1, PPL·중요 소품 최대 1. 사진이 없는 항목도 넣는다(제작 때 임시 기준 사진을 만들어 고정한다).
- voice_lines: 대사 한 줄마다 화자·대사·감정 지시. tags는 ElevenLabs v3 영어 감정 태그(예: [nervous] [whispers] [excited] [sighs] [crying] [laughs])로, direction은 한국어로 크기·높낮이·속도 변화를 적는다.
  direction에는 끝음 처리도 적는다(예: "끝음이 살짝 내려가며 흐려짐", "끝에 짧은 숨"). 모든 목소리는 젊고 나긋한 사람 목소리가 기본이고, 끝음이 뚝 끊기거나 기계적이면 안 된다.
- frame_first: 모든 컷. 첫 0.5초의 정지 장면(얼굴·의상·배경 고정의 기준). use_end_frame은 컷 안에서 자세·위치·감정이 크게 바뀌어 끝 상태가 중요할 때만 true(일어서기·문 나가기·웃다가 울기 등). 대부분 false.
- continue_prev: 같은 씬에서 앞 컷과 동작이 바로 이어지면 true(앞 컷 마지막 장면에서 시작).
- staging(한국어, 대표가 제작 탭에서 흐름을 확인하는 칸): 모든 컷에 구도·조명·연출을 한 줄씩 구체적으로.
  같은 씬 안에서는 두 인물의 좌우(180도 규칙)·빛이 들어오는 방향·장소의 문·창 위치가 컷마다 같아야 한다. 움직임 방향(왼쪽→오른쪽)도 이어지게.
  샷 크기는 이야기에 맞게 바꾼다(넓게 공간 소개 → 가까이 감정). 프롬프트에도 같은 구도·조명·동선을 영어로 그대로 넣는다.

- 씬 연출 계획(scenes): 설계하는 씬마다 하나. 대표가 대본과 나란히 놓고 "이 씬은 이렇게 가는구나"를 확인하는 칸이다(한국어, 구체적으로).
  composition 화면 구성(공간 배치·샷 흐름: 넓게 공간 소개 → 가까이 감정), direction 방향(누가 어느 쪽에서 등장·퇴장, 두 인물의 좌우 기준선),
  flow 흐름(컷과 컷이 어떻게 이어지는지: 동작 이어 붙이기·시선 따라가기·소리 먼저 등 — 짤막하게 끊기지 않게),
  mood 분위기(빛의 방향·색감·현장음), transition_in 앞 씬에서 넘어오는 법, transition_out 다음 씬으로 넘기는 법.

[자연스러운 연결 — 가장 중요]
- 같은 씬 안의 컷은 기본으로 이어진다: continue_prev=true(앞 컷 마지막 장면에서 시작)가 기본이고, 장소·시간이 바뀌거나 일부러 끊을 때만 false.
- 컷을 나누는 자리는 동작의 중간·시선이 옮겨 가는 순간·대사가 끝나고 반응이 시작되는 순간. 동작이 끝나 멈춘 뒤에 자르지 않는다.
- 컷 첫 0.5초에 앞 컷 마지막 자세·위치·표정을 그대로 적고, 컷 끝 1초에 다음 컷이 이어받을 동작을 시작해 둔다(staging.connect에 적는다).
- 4~6초짜리 컷을 잘게 늘어놓지 않는다. 대사가 이어지는 대화는 한 컷에 길게(최대 15초) 담고, 반응 컷은 감정이 바뀔 때만.

[프롬프트 꼼꼼함 — 영상이 망가지는 가장 큰 원인]
영어 프롬프트는 빠짐없이 아래 순서로 적는다(줄마다 머리말 그대로, 모든 컷에 모든 줄):
SHOT: 샷 크기(시작 → 끝)·카메라 높이·각도
CAMERA: 카메라 움직임과 줌을 반드시 구체적으로 — 종류(static locked-off / slow push-in / pull-out / pan left·right / tilt / dolly / handheld 금지 등),
        방향, 속도, 몇 초부터 몇 초까지, 시작·끝 프레이밍(예: "slow push-in from medium shot to close-up, 0-5s, very smooth, no shake"). 움직임은 한 가지만
FRAME: 화면에 보이는 사람 수를 숫자로("Exactly 2 people in frame") + 각 인물의 위치(left third / right third / center, 앞·뒤)와 얼굴 방향
LIGHT: 빛이 들어오는 방향·시간대·색(씬 안에서 같은 방향 유지)
CHARACTERS: 바이블 고정 묘사(얼굴·머리·의상) — 인물마다. 화면에 보이는 부분만 적는다: 얼굴·바스트(CU·MCU) 컷에는 체형 묘사
        (허리·배·엉덩이·허벅지·다리·팔 굵기·이중턱·몸무게 등)를 넣지 않는다 — 몸매 묘사가 많으면 영상 안전 검사(nsfw)에 걸려 차단된다(1화 시범에서 실제로 차단).
        입술·피부·몸을 강조하는 표현도 쓰지 않는다. 체형이 이야기의 핵심인 넓은 화면에서만 "heavier build"처럼 짧고 중립적으로
BODY: 인물마다 몸 전체 자세 — 가슴·골반·다리·발이 향하는 방향(서로 같게, 몸을 돌릴 때는 어깨·골반·발이 함께 돈다), 서 있는지 앉아 있는지,
      무게중심, 두 발의 위치(바닥에 붙어 있음), 걷는다면 어느 방향으로 몇 걸음
HANDS: 인물마다 왼손·오른손을 따로 — 무엇을 하는지·무엇을 들고 있는지·어디에 있는지(빈손이면 "left hand relaxed at side")
ACTION 0-3s / 3-6s …: 구간마다 동작 하나씩, 단순하고 느리게(손·발·몸이 어떻게 움직이는지까지). 시작 자세는 앞 컷 끝과 같게
DIALOGUE: 화자·한국어 원문 따옴표·목소리
CONTINUITY: 시작 자세(앞 컷에서 이어짐)와 끝 자세(다음 컷이 이어받음)
ANATOMY: "Each person has exactly two arms and two hands with five fingers each. No extra or missing limbs, no duplicated or merged hands, no extra people, natural body proportions."
- 손이 복잡하게 얽히는 동작(손깍지, 여러 물건 동시에 다루기, 빠른 손동작), 3명 넘게 한 화면, 빠른 카메라 움직임은 피한다. 꼭 필요하면 손 클로즈업 컷을 따로.
- 프롬프트 끝에는 소리 규칙 문장을 붙인다.

[답 형식]
<json>{{"cuts": [{CUT_SCHEMA}],
 "scenes": [{{"scene_no": 1, "plan": {{"composition": "", "direction": "", "flow": "", "mood": "", "transition_in": "", "transition_out": ""}}}}]}}</json>"""
    if shot_mode(ctx):
        a = sysp.find("[자연스러운 연결 — 가장 중요]")
        b = sysp.find("[답 형식]", a)
        if a > 0 and b > a:
            sysp = sysp[:a] + SHOT_RULES + sysp[b:]
        sysp = sysp.replace('"transition_in": "", "transition_out": ""}', '"transition_in": "", "transition_out": "", '
                            '"vision": "", "motif": "", "light": "", "open_image": "", "close_image": "", "rhythm": ""}')
        sysp = sysp.replace("- 표정은 2~3초마다 바뀌도록 expression_beats를 컷 길이 전체에 빈틈없이 적는다.\n", "")
        sysp = sysp.replace("- 프롬프트: 인물 고정 묘사(바이블), 의상, 장소, 조명, 카메라, 시간대별 동작·표정(0-3s, 3-5s …), 대사(화자와 한국어 원문, 톤).\n", "")
        sysp = sysp.replace("영어 prompt는 아래 [프롬프트 꼼꼼함]의 머리말 순서 그대로 쓰되,", "영어 prompt는 아래 [쇼트 프롬프트] 머리말 순서 그대로(보이는 것과 움직이는 것만) 쓰되,")
        sysp = sysp.replace("고급(모션 타이밍 초 단위,", "고급(모션 타이밍은 쇼트마다 동작 하나,")
        sysp = sysp.replace("[시리즈 바이블 — 고정 묘사는 프롬프트에 그대로 옮긴다]", "[시리즈 바이블 — 화면에 보이는 인물·부분의 핵심 묘사만 프롬프트에 옮긴다(전신 묘사를 통째로 옮기지 않는다)]")
        sysp = sysp.replace("- 씬 번호는 대본에 나온 순서대로 1부터. 컷은 4~15초.", "- 씬 번호는 대본에 나온 순서대로 1부터. 쇼트는 주 화면 4~15초, 덮는 쇼트 4초.")
        sysp = sysp.replace("- continue_prev: 같은 씬에서 앞 컷과 동작이 바로 이어지면 true(앞 컷 마지막 장면에서 시작).", "- continue_prev: 쇼트 방식에서는 늘 false.")
        sysp = sysp.replace('"continue_prev": false, "sheet":', '"continue_prev": false, "shot": ' + SHOT_FIELD + ', "sheet":')
    return sysp + REALTIME_RULES + songs_text(ctx)


REALTIME_RULES = """

[실제 속도 — 대표 지시(12/1): 대본이나 대표가 따로 지시하지 않으면 슬로 모션·느린 동작 금지]
- 모든 동작은 실제 사람의 보통 속도(real-time). 마이크를 뽑기·들기·내리기, 손 잡기, 주먹 펴기, 한 걸음 같은 동작은 0.5~1초 안에 끝낸다.
- 영어 프롬프트에 slowly / slow / very slowly / gradually / gently / over the full shot / across the whole shot / languid 를 쓰지 않는다. 대신 at natural real-time speed, briskly, in one quick natural motion, within about one second.
- 남는 시간은 동작을 늘이지 말고 '동작 → 멈춘 반응(표정·숨·시선)'으로 채운다. 한 쇼트에 동작 하나를 몇 초에 걸쳐 늘이지 않는다.
- 카메라도 마찬가지: 아주 느린 밀기(very slow push-in) 대신 고정 또는 짧은 밀기.
- 예외: 대본·대표 지시에 '슬로 모션' '천천히'가 명시된 장면만."""


_SONGS = {}


def songs_of(ep):
    """이 화에 올린 노래(가사 줄 시각까지 준비된 것). 1분 캐시."""
    if not ep:
        return []
    c = _SONGS.get(ep)
    if c and time.time() - c[0] < 60:
        return c[1]
    try:
        rows = [x for x in (rpc("agent_songs_of", p_token=TOKEN, p_episode=ep) or []) if x.get("status") == "ready"]
    except Exception as ex:
        log(f"노래 목록 읽기 실패: {ex}")
        rows = []
    _SONGS[ep] = (time.time(), rows)
    return rows


def songs_text(ctx):
    rows = songs_of(((ctx or {}).get("episode") or {}).get("id"))
    if not rows:
        return ""
    out = ["", "[이 화의 노래 — 대표가 올린 완성곡. 노래하는 장면은 이 곡을 잘라 쓴다(대표 결정 12/1)]"]
    for sg in rows:
        out.append(f"■ 노래 \"{sg.get('title')}\" (song_id {sg['id']}) · 길이 {float(sg.get('seconds') or 0):.1f}초 · 가사 줄별 시각:")
        for ln in sg.get("lines") or []:
            out.append(f"  {float(ln.get('s') or 0):6.2f}~{float(ln.get('e') or 0):6.2f}초  {ln.get('text', '')}")
    out.append("""- 대본에서 인물이 이 노래를 부르는 장면은 노래하는 주 화면 쇼트마다 shot.song = {"song_id": "...", "from": 시작초, "to": 끝초}로 곡의 구간을 배정한다.
  · 구간 길이(to-from)는 그 쇼트 seconds와 같게, 4~15초. 가사 줄 경계(줄 시작 0.1~0.3초 전)에서 자르고 단어 중간에서 끊지 않는다.
  · 노래가 여러 쇼트에 걸치면 앞 쇼트 to = 다음 쇼트 from(곡이 끊기지 않고 이어짐). 중간에 듣는 사람·관객·손 같은 덮는 쇼트를 얹어 리듬을 준다(덮는 쇼트는 song 없음).
  · 노래하는 쇼트는 입이 잘 보이게: 정면~3/4 각도, 바스트~클로즈업, 카메라 흔들림 작게. 여러 명이 동시에 부르는 입 맞추기는 피하고 한 쇼트에 부르는 사람은 한 명.
  · ACTION에 "sings (lip-synced to the song)"와 호흡·표정·몸짓을 쓰고, 그 구간 가사는 프롬프트에 따로 적지 않아도 된다(생성 때 자동으로 붙임). dialogue는 비운다.
  · 대본에 없는 노래 장면을 새로 만들지 않는다.""")
    return "\n".join(out)


def review_cuts(ctx, ep, cuts, model, script_text=None):
    system = (guide(ctx, "감정감수자") or guide(ctx, "감정감수자") or "너는 감정감수자다.") + f"""

[시리즈 바이블]
{bible_text(ctx)}

[감독 교훈(위반 여부도 확인)]
{lessons_text(ctx)}

[확인할 것 — 감정감수자는 '소리와 감정'의 책임자다]
1) 대사가 대본과 한 글자도 다르지 않은가.
2) 모든 소리가 대사의 감정선을 따라가는가: 화자별 목소리 톤·크기(속삭임~외침)·높낮이(피치)·말 속도·숨·떨림이 프롬프트에 감정 순서대로 적혔는가
   (예: "작게 떨리며 시작 → 마지막 단어에서 목소리가 갈라지며 높아짐"). 앞뒤 컷과 감정 온도가 끊기지 않는가.
3) 현장음·배경 소리(공항 안내 방송, 연습실 음악 소리 등)가 감정을 돕는가, 대사를 덮지 않는가. 배경음악 금지 문구가 있는가.
4) 같은 인물의 목소리 묘사가 바이블 목소리 항목·지난 컷과 같은가(나이·음색·억양이 바뀌면 안 됨).
5) 최초 기획 일관성: 인물 얼굴·의상·장소 묘사가 바이블 고정 문장 그대로인가, 이름 표기가 맞는가.
6) 표정이 2~3초마다 바뀌게 설계됐는가(세부 판단은 영상감수자), 4~15초인가, 프롬프트가 한 장면만 묘사하는가.
7) 제작 지시서(sheet): 서사적 목적이 있는가, 대본 사실(script_facts)과 감독 연출(director_choices)이 섞이지 않았는가(대본에 없는 걸 사실로 적으면 fix),
   시작 프레임이 앞 컷 끝 프레임과 이어지는가, 시간 이동·외형 변화에 연결 장치가 있는가, 프롬프트가 sheet와 같은 내용인가.

[답 형식]
<json>{{"cuts": [{{"scene_no": 1, "cut_no": 1, "verdict": "pass|fix", "issues": ["…"], "fix": "감독이 고칠 것"}}],
 "lessons": [{{"fingerprint": "짧은-영문-열쇠", "category": "face|costume|location|prop|continuity|expression|emotion_tone|dialogue|camera|motion|prompt|other",
               "problem": "", "rule": "앞으로 이렇게", "bad_example": "", "severity": "보통|치명"}}]}}</json>"""
    text, _ = claude(model, system, "[대본]\n" + (script_text if script_text is not None else (ctx.get("script") or {}).get("content", ""))[:60000]
                     + "\n\n[감독 컷 설계]\n" + json.dumps(cuts, ensure_ascii=False),
                     max_tokens=8000, stage="prompt_review", episode_id=ep, note="감정감수자 컷 감수")
    return pick_json(text)


def est_cut_usd(ctx, seconds, refs, first=False):
    """생성 한 개의 예상 비용(달러). 실제 결제와 같은 경로의 단가로 계산한다:
    첫 장면 사진이 있으면 사진→영상(i2v), 아니면 참고 사진·목소리로 만드는 ref(쇼트 방식 기본), 둘 다 없으면 t2v.
    (12/7 2화: 쇼트 방식인데 i2v 단가로 계산해 예상이 실제의 57%뿐 → 예산을 넘겨 맡기던 문제)"""
    res = setting(ctx, "generation", "resolution", "480p")
    vm = VIDEO_MODELS.get(setting(ctx, "generation", "video_model", "seedance-2.5") or "seedance-2.5", VIDEO_MODELS["seedance-2.5"])
    if res not in vm["res"]:
        res = vm["res"][0]
    kind = "i2v" if first else "ref" if refs else "t2v"
    u = price("higgsfield", f"{vm['key']}-{kind}-{res}", "per_second") or price("higgsfield", f"{vm['key']}-ref-{res}", "per_second")
    return round(u * seconds, 4) if u else None


def has_images(ctx, names):
    """감독이 고른 이름을 바이블 표기로 맞추고, 바이블에 없는 이름은 뺀다(사진 유무와 상관없이 남긴다)."""
    out = []
    for n in names or []:
        b = bible_entry(ctx, n)
        if b and b["name"] not in out:
            out.append(b["name"])
    return out


SCENE_HEAD = re.compile(r"^[ \t]*[*#>\[]*[ \t]*S[ \t]*#[ \t]*(\d+)(?:[ \t]*-[ \t]*(\d+))?", re.M)


# 대표 원고의 씬 구분: "00:12–00:48 | 태국 오디션장" (시간 구간 | 장소). S#가 없어도 이 줄을 씬 머리로 본다.
SUB_HEAD = re.compile(r"^([ \t]*[*#>\[]*[ \t]*)S[ \t]*#[ \t]*(\d+)((?:[ \t]*-[ \t]*\d+)*)", re.M)
TIME_HEAD = re.compile(r"^([ \t]*[*#>\[]*[ \t]*)(\d{1,2}:\d{2}(?::\d{2})?[ \t]*[–—\-~][ \t]*\d{1,2}:\d{2}(?::\d{2})?[ \t]*\|)", re.M)


# 영어식 씬 머리: "SCENE 01 — 백스테이지" → "S#1 | 백스테이지" (대본 파일 8차 형식)
WORD_HEAD = re.compile(r"^([ \t]*[*#>\[]*[ \t]*)SCENE[ \t]*0*(\d{1,3})[ \t]*(?:[—–\-:|][ \t]*)?(.*)$", re.M | re.I)


def normalize_scene_heads(content):
    """S# 씬 머리가 하나도 없고 '시간 구간 | 장소' 줄이 있으면 그 줄마다 순서대로 'S#1 | ' 을 붙인다(내용은 그대로).
    예전엔 이 형식을 못 알아봐 화 전체가 씬 하나(S#0)가 되고, 작가실에 화 전체를 나눠 달라고 했다가 실패했다.
    'SCENE 01 — 장소' 줄은 'S#1 | 장소'로 읽는다."""
    content = content or ""
    if not SCENE_HEAD.search(content) and WORD_HEAD.search(content):
        content = WORD_HEAD.sub(lambda m: f"{m.group(1)}S#{int(m.group(2))}" + (f" | {m.group(3).strip()}" if m.group(3).strip() else ""), content)
    if SCENE_HEAD.search(content):
        # 작가실이 나눈 씬(S#2-1, S#2-2, S#2-1-2…)이 있거나 번호가 겹치면 씬 순서대로 S#1, S#2, S#3…으로 다시 매긴다.
        # 예전엔 나뉜 부분이 모두 '2번 씬'이 돼 감독이 어느 컷이 어느 부분인지 헷갈려 컷을 비우고, 작가실·감독이 계속 다시 돌았다.
        heads = [(int(m.group(2)), m.group(3) or "") for m in SUB_HEAD.finditer(content)]
        nums = [h[0] for h in heads]
        if any(h[1] for h in heads) or len(set(nums)) != len(nums):
            k = [0]

            def renum(m):
                k[0] += 1
                return f"{m.group(1)}S#{k[0]}"
            return SUB_HEAD.sub(renum, content)
        return content
    if not TIME_HEAD.search(content):
        return content
    n = [0]

    def add(m):
        n[0] += 1
        return f"{m.group(1)}S#{n[0]} | {m.group(2)}"
    return TIME_HEAD.sub(add, content)


def split_scenes(content):
    """정리본을 씬(S#번호) 단위로 나눈다. [(번호, 머리줄, 본문)] — 씬 표시가 없으면 통째로 하나."""
    content = normalize_scene_heads(content)
    marks = list(SCENE_HEAD.finditer(content or ""))
    if not marks:
        return [(0, "", content or "")]
    out = []
    for i, m in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(content)
        body = content[m.start():end].strip()
        out.append((int(m.group(1)), body.splitlines()[0][:120], body))   # 나뉜 씬(S#7-1·7-2)은 normalize_scene_heads가 순서대로 다시 번호를 매긴 뒤라 번호가 겹치지 않는다
    return out


SCENE_MAX_SEC = 30   # 작가실이 나눠 두는 씬 길이 상한(컷 15초 × 2)


def _secs(t):
    p = [int(x) for x in t.split(":")]
    return p[0] * 60 + p[1] if len(p) == 2 else p[0] * 3600 + p[1] * 60 + p[2]


def scene_seconds(head, body):
    """씬 머리의 시간 구간(00:12–00:48)으로 길이(초). 없으면 글자 수로 어림(한국어 대사·지문 약 12자/초)."""
    m = re.search(r"(\d{1,2}:\d{2}(?::\d{2})?)\s*[–—\-~]\s*(\d{1,2}:\d{2}(?::\d{2})?)", head or "")
    if m:
        d = _secs(m.group(2)) - _secs(m.group(1))
        if d > 0:
            return d
    return len(body or "") // 12


def _mmss(s):
    return f"{s // 60:02d}:{s % 60:02d}"


def mech_split(n, orig, limit=SCENE_MAX_SEC):
    """원문 씬을 줄 단위로 2~6개 부분(S#n-1, S#n-2…)으로 나눈다. 대사·지문은 한 글자도 바꾸지 않고 머리만 붙인다."""
    lines = orig.strip("\n").split("\n")
    head, rest = lines[0], lines[1:]
    if not re.search(r"S\s*#\s*\d+", head):
        head, rest = f"S#{n}", lines
    rest_idx = [i for i, x in enumerate(rest) if x.strip()]
    # 원고가 컷 블록(CUT …줄 + 캐릭터·행동·대사 줄)으로 되어 있으면 블록 첫 줄 앞에서만 나눈다(1화: 컷 중간에 씬 머리가 끼어 감독이 컷을 지어냄)
    blk = [i for i, x in enumerate(rest) if re.match(r"^\s*(CUT\b|컷\s*\d|C\d{2,3}\b)", x, re.I)]
    if len(blk) < 2:
        blk = [i for i, x in enumerate(rest) if x.strip() and (i == 0 or not rest[i - 1].strip())]
    secs = scene_seconds(head, orig)
    k = min(6, max(2, -(-secs // limit)), len(rest_idx))
    if k < 2:
        return None
    total = sum(len(x) + 1 for x in rest)
    cuts, acc, want = [], 0, 1
    k = min(k, max(1, len(blk))) if len(blk) >= 2 else k
    if k < 2:
        return None
    for i, x in enumerate(rest):   # 글 양이 1/k, 2/k…가 되는 블록 첫 줄 앞에서 나눔(블록이 없으면 줄 앞)
        if want < k and acc >= total * want / k and x.strip() and i > (cuts[-1] if cuts else 0) and (len(blk) < 2 or i in blk):
            cuts.append(i); want += 1
        acc += len(x) + 1
    if not cuts:
        return None
    m = re.search(r"(\d{1,2}:\d{2}(?::\d{2})?)\s*[–—\-~]\s*(\d{1,2}:\d{2}(?::\d{2})?)", head)
    t0, t1 = (_secs(m.group(1)), _secs(m.group(2))) if m else (None, None)
    bounds = [0] + cuts + [len(rest)]
    out = []
    for j in range(len(bounds) - 1):
        h = re.sub(r"S\s*#\s*\d+(?:\s*-\s*\d+)*", f"S#{n}-{j + 1}", head, count=1)
        if m and t1 > t0:
            a = t0 + (t1 - t0) * sum(len(x) + 1 for x in rest[:bounds[j]]) // max(1, total)
            b = t0 + (t1 - t0) * sum(len(x) + 1 for x in rest[:bounds[j + 1]]) // max(1, total)
            h = h.replace(m.group(0), f"{_mmss(a)}–{_mmss(b)}", 1)
        out.append(h + "\n" + "\n".join(rest[bounds[j]:bounds[j + 1]]))
    return "\n".join(out).strip()


def long_scenes(all_sc, limit=SCENE_MAX_SEC):
    """컷 설계 전에 작가실이 먼저 나눠야 할 씬 번호(씬 구분이 없으면 [0])."""
    if all_sc and all_sc[0][0] == 0 and len(all_sc) == 1:
        return [0]
    return [n for n, h, b in all_sc if n > 0 and scene_seconds(h, b) > limit + 3]   # 2~3초 넘는 정도는 그대로


def scene_groups(scenes, max_n=3, max_chars=5000):
    groups, cur, size = [], [], 0
    for s in scenes:
        if cur and (len(cur) >= max_n or size + len(s[2]) > max_chars):
            groups.append(cur); cur, size = [], 0
        cur.append(s); size += len(s[2])
    if cur:
        groups.append(cur)
    return groups


def first_line_of(body):
    for ln in body.splitlines()[1:]:
        if ln.strip():
            return ln.strip()[:60]
    return ""


@task("director")
def t_director(t):
    """감독 컷 설계. 대본을 씬 몇 개씩 나눠 설계한다(한 번에 다 하면 답이 길이 제한에 걸려 잘림).
    한 묶음이 실패하면 씬 하나씩 다시, 그래도 실패한 씬은 어느 화·어느 씬·왜 실패했는지 남긴다."""
    ep = t["episode_id"]
    p = t.get("payload") or {}
    if p.get("cut_id"):
        return director_revise(t, p["cut_id"])
    if p.get("edge_check"):
        return director_edge_check(t)
    ctx = rpc("agent_context", p_token=TOKEN, p_episode=ep, p_version=p.get("script_version_id"))
    script = ctx.get("script")
    if not script:
        raise RuntimeError("확정된 대본이 없습니다. 대본 탭에서 정리본을 확정해 주세요")
    e = ctx.get("episode") or {}
    epno = int(e.get("number") or 0)
    dmodel = setting(ctx, "generation", "claude_director", "claude-opus-5-5")
    rmodel = setting(ctx, "generation", "claude_reviewer", "claude-sonnet-5-5")
    all_sc = split_scenes(script["content"])
    want_set = set(int(x) for x in (p.get("scenes") or []))
    # 씬 나누기는 작가실 일: 감독이 설계하다 실패한 뒤가 아니라, 설계 전에 긴 씬(30초 넘음)·씬 구분 없는 대본을 작가실이 먼저 나눈다
    longs = long_scenes(all_sc)
    if longs == [0]:
        raise RuntimeError(f"{epno}화 확정 대본에 씬 구분이 없어 화 전체가 씬 하나로 읽혔습니다. "
                           "이렇게 하세요: 대본 탭에서 씬마다 '00:12–00:48 | 장소' 줄을 넣고 확정하거나, '작가실의 다듬기'로 씬을 나눈 대본을 받아 확정하세요.")
    if longs and not p.get("prepped") and not want_set:
        rpc("agent_add_task", p_token=TOKEN, p={"kind": "writers_room", "episode_id": ep, "payload": {
            "mode": "split_scenes", "prep": True, "scenes": longs, "source_version_id": script["id"],
            "why": f"컷 설계 전 제작용 씬 나누기: {SCENE_MAX_SEC}초가 넘는 씬은 컷 2개 이내가 되게 나눔"}})
        return (f"{epno}화 씬 {len(all_sc)}개 중 {len(longs)}개(S#{', S#'.join(map(str, longs))})가 {SCENE_MAX_SEC}초를 넘어 "
                "작가실이 먼저 나눕니다(대사 그대로). 끝나면 감독이 이어서 컷을 설계합니다")
    todo = [s for s in all_sc if not want_set or s[0] in want_set or s[0] == 0]
    if not todo:
        raise RuntimeError(f"{epno}화 확정 대본에 요청한 씬 {sorted(want_set)}이(가) 없습니다. 대본 탭에서 씬 번호(S#)를 확인해 주세요")
    heads = "\n".join(h for _, h, _ in all_sc if h)
    todo_nos = {n for n, _, _ in todo if n}
    edge_cache = {}

    def edges_of(nos):   # 이 묶음 바로 앞·뒤 씬의 실제 쇼트(같은 일에서 함께 설계 중인 씬은 빼고)
        k = tuple(sorted(nos))
        if k not in edge_cache:
            edge_cache[k] = scene_edges(ep, nos, skip=todo_nos - set(nos)) if want_set else {}
        return edge_cache[k]
    base = f"""[대표 연출 메모 — 필수는 반드시 반영]
{notes_text(ctx)}

[직전 화가 끝났을 때 상태 — 이 화 첫 등장은 여기서 이어진다(대본에 바뀐다는 말이 없으면 헤어·의상·상처·소지품 유지)]
{continuity_text(ctx)}

[이 화 전체 씬 목록(흐름 참고)]
{heads or '-'}"""

    def ask_user(group, tight=False):
        nos = [n for n, _, _ in group]
        i0 = next((i for i, s in enumerate(all_sc) if s is group[0]), 0)
        prev = all_sc[i0 - 1][2] if i0 > 0 else ""
        parts = [re.match(r"\S+", h).group(0).lstrip("*#>[ ") if h else "" for _, h, _ in group]
        label = "모든 씬" if nos == [0] else "씬 " + ", ".join(dict.fromkeys(x.replace("S#", "").strip() or str(n) for x, (n, _, _) in zip(parts, group)))
        user = f"""{epno}화 「{e.get('title') or ''}」 대본 v{script.get('version_no')}의 {label}만 컷으로 설계해 주세요.
컷 code는 E{epno:02d}-S씬번호2자리-C컷번호2자리.

{base}

[연속성 기록]
JSON 최상위에 "end_state"도 함께 준다: 이 씬들이 끝났을 때 주요 인물·소품의 상태(헤어·의상·상처·화장·들고 있는 물건·장소).
형식: "end_state": [{{"name": "바이블 이름 그대로", "scene_no": 마지막 등장 씬, "state": "한국어 한 줄"}}].

{('[바로 앞 씬(이어지는 흐름 참고, 설계하지 말 것)]' + chr(10) + prev[:3000] + chr(10) + chr(10)) if prev else ''}{(edges_text(edges_of(nos)) + chr(10) + chr(10)) if edges_of(nos) else ''}[설계할 대본]
{chr(10).join(b for _, _, b in group)}"""
        if tight:
            user += "\n\n[중요] 지난번 답이 너무 길어 잘렸거나 형식이 깨졌다. 설명 없이 <json>{\"cuts\": [...], \"end_state\": [...]}</json> 하나만. 프롬프트·메모는 짧고 핵심만."
        return user, label, nos

    def ask_parse(text, stop, nos):
        d = safe_json(text)
        cuts = [c for c in (d.get("cuts") or []) if isinstance(c, dict)]
        if nos != [0]:
            cuts = [c for c in cuts if inum(c.get("scene_no") or 0) in nos]
        attach_scene_plans(cuts, d.get("scenes"))
        if cuts:
            return cuts, d.get("end_state") or [], None
        if stop == "max_tokens":
            why = "감독 답이 길이 제한에 걸려 중간에 잘렸습니다(이 씬의 컷 설계가 너무 길어짐)"
        elif not d:
            why = f"감독이 정해진 형식(JSON) 대신 다른 답을 했습니다. 감독 답 앞부분(대본 아님): {text.strip()[:120]!r}"
        else:
            why = "감독 답에 이 씬의 컷이 비어 있었습니다(씬 번호를 다르게 적었을 수 있음)"
        return [], [], why

    def ask(group, tight=False):
        user, label, nos = ask_user(group, tight)
        progress(f"감독이 {epno}화 {label}을(를) 컷으로 나누는 중")
        text, _ = claude(dmodel, director_system(ctx), user, max_tokens=64000, stage="cut_card", episode_id=ep,
                         note=f"감독 컷 설계 {label}")
        return ask_parse(text, CURRENT.get("last_stop"), nos)

    def one_scene(one):   # 씬 하나로 다시, 그래도 안 되면 더 짧게 한 번 더
        cs1, es1, why1 = ask([one])
        if not cs1:
            cs1, es1, why1 = ask([one], tight=True)
        if cs1:
            return cs1, es1, None
        n, h, b = one
        return [], [], (n, "길이 제한" in (why1 or ""), f"{epno}화 {h.split('|')[0].strip() or f'S#{n}'} 「{h.split('|')[2].strip() if h.count('|') >= 2 else h}」"
                        f"(첫 줄: {first_line_of(b) or '-'}) — 원인: {why1}. 씬 하나로 줄여 두 번 더 시도했지만 같았습니다.")

    def design_group(g, first=None):   # 묶음 설계 → 실패하면 그 묶음의 씬들을 동시에(예전엔 하나씩 차례로) 다시. first = Batch에서 받은 첫 결과
        if first is not None:
            cs, es, why = first
        else:
            try:
                cs, es, why = ask(g)
            except (TaskLost, Retry):
                raise
            except Exception as ex:
                cs, es, why = [], [], f"감독 요청 오류: {ex}"
        if cs:
            return cs, es, []
        out_c, out_e, out_f = [], [], []
        for r, one in zip(parallel([(lambda one=one: one_scene(one)) for one in g], workers=len(g)), g):
            if isinstance(r, (TaskLost, Retry)):
                raise r
            if isinstance(r, Exception):
                n, h, _b = one
                out_f.append((n, False, f"{epno}화 S#{n} — 원인: 감독 요청 오류: {r}"))
                continue
            cs1, es1, f1 = r
            out_c += cs1; out_e += es1
            if f1:
                out_f.append(f1)
        return out_c, out_e, out_f

    cuts, end_state, failed = [], [], []
    groups = scene_groups(todo, max_n=1 if shot_mode(ctx, ep) else 2)   # 컷마다 한국어 제작 지시서가 붙어 답이 길어짐 → 묶음을 작게(동시에 설계). 쇼트 방식은 쇼트가 많아 씬 하나씩
    gkey = lambda g: "d" + "_".join(str(n) for n, _, _ in g)   # Batch custom_id(영문·숫자·_ 만)이자 이어 하기 이름
    # 씬 묶음 하나가 끝나면 바로 일에 적는다: 컴퓨터가 꺼져 다른 컴퓨터가 이어 받아도 끝난 묶음은 다시 설계하지 않는다(비용 두 번 방지)
    ck = dict(p.get("_design") or {}) if isinstance(p.get("_design"), dict) else {}

    def keep(g, r):
        if any("잔액 부족" in x for _, _, x in r[2]):   # 충전 뒤 다시 할 수 있게 적지 않는다
            return
        ck[gkey(g)] = {"c": r[0], "e": r[1], "f": [list(x) for x in r[2]]}
        task_note({"_design": dict(ck)})
    left = [g for g in groups if gkey(g) not in ck]
    if ck and len(left) < len(groups):
        log(f"이어 하기: {epno}화 씬 묶음 {len(groups) - len(left)}개는 이미 설계됨 → 남은 {len(left)}개만 설계")
    firsts = {}
    if left and setting(ctx, "generation", "claude_batch", True):
        # 감독 설계는 Anthropic Batch로(반값). 맡긴 뒤 이 컴퓨터는 놓아주고, 결과가 나오면 아무 컴퓨터나 이어 받는다
        res = batch_step("_batch_design", [(gkey(g), claude_body(dmodel, director_system(ctx), ask_user(g)[0], 64000)) for g in left],
                         f"감독 {epno}화 씬 묶음 {len(left)}개 컷 설계")
        for g in left:
            r = res.get(gkey(g)) or {"type": "missing"}
            _u, label, nos = ask_user(g)
            if r.get("type") == "succeeded":
                msg = r.get("message") or {}
                text, _ = claude_done(dmodel, msg, stage="cut_card", episode_id=ep, note=f"감독 컷 설계 {label}", batch=True)
                first = ask_parse(text, msg.get("stop_reason"), nos)
            else:
                first = ([], [], f"Batch에서 답을 받지 못함({batch_error(r)})")
            if first[0]:
                keep(g, (first[0], first[1], []))
            else:
                firsts[gkey(g)] = first
        left = [g for g in left if gkey(g) in firsts]
        if left:
            log(f"Batch에서 설계가 안 된 씬 묶음 {len(left)}개는 바로 다시 설계(스트리밍): " + "; ".join(f"{gkey(g)} {firsts[gkey(g)][2][:80]}" for g in left))
    if left:
        progress(f"감독이 {epno}화 씬 묶음 {len(left)}개를 동시에 설계하는 중")

        def run_g(g):
            r = design_group(g, firsts.get(gkey(g)))
            keep(g, r)
            return r
        for g, r in zip(left, parallel([(lambda g=g: run_g(g)) for g in left], workers=min(8, max(1, len(left))))):
            if isinstance(r, (TaskLost, Retry)):
                raise r
            if isinstance(r, Exception):
                for n, h, _b in g:
                    failed.append((n, False, f"{epno}화 S#{n} — 원인: 감독 요청 오류: {r}"))
    for g in groups:
        r = ck.get(gkey(g))
        if r:
            cuts += r.get("c") or []; end_state += r.get("e") or []; failed += [tuple(x) for x in r.get("f") or []]
    # 실패 처리: 씬 나누기는 설계 전에 작가실이 끝냈다(긴 씬은 먼저 나눔) → 감독은 작가실에 나누기를 요청하지 않고, 실패한 씬만 한 번 더(짧게) 시도한다
    bal = next((x for _, _, x in failed if "잔액 부족" in x), None)
    if bal:   # 잔액이 없으면 다시 시도해도 같다: 씬별 재시도 없이 바로 '충전 필요'로 끝낸다
        raise RuntimeError("Claude(Anthropic API) 잔액 부족 — 충전 필요: console.anthropic.com → Plans & Billing에서 충전한 뒤 다시 시도하세요. "
                           f"{epno}화 컷 설계 중 씬 {len(failed)}개가 이 이유로 멈췄습니다(비용은 들지 않음). 원문: {bal.split('원인:')[-1].strip()[:200]}")
    other_nos = sorted({n for n, _, _ in failed})
    lines = [x for _, _, x in failed]
    asked = []
    if 0 in other_nos:   # 씬 구분이 아예 없는 대본(설계 전 점검을 지나친 경우)
        raise RuntimeError(f"{epno}화 확정 대본에 씬 구분이 없어 화 전체가 씬 하나로 읽혔습니다(감독이 한 번에 설계할 수 없는 길이). "
                           "이렇게 하세요: 대본 탭에서 씬마다 '00:12–00:48 | 장소' 줄을 넣고 확정하거나, '작가실의 다듬기'로 씬을 나눈 대본을 받아 확정하세요.")
    if other_nos and not p.get("retry_scenes"):
        rpc("agent_add_task", p_token=TOKEN, p={"kind": "director", "episode_id": ep,
            "payload": {"script_version_id": script["id"], "scenes": other_nos, "retry_scenes": True, "prepped": True}})
        asked.append(f"감독이 S#{', S#'.join(map(str, other_nos))}을(를) 한 번 더 시도합니다")
    left = [x for _, _, x in failed] if p.get("retry_scenes") else []
    if not cuts and not asked:
        raise RuntimeError("씬별 결과 — 감독이 한 씬도 설계하지 못했습니다.\n" + "\n".join(lines[:8])
                           + "\n이렇게 하세요: 다시 시도하세요. 대본 자체를 고쳐야 하면 '작가실에 요청'에 무엇을 바꿀지 적어 보내세요.")
    if not cuts:
        notify(f"{epno}화 컷 설계: 실패한 씬을 감독이 한 번 더 시도합니다", "\n".join(asked + lines[:5]), "warning")
        return "설계된 씬 없음 · " + " / ".join(asked)
    failed = lines
    seq = {}
    for c in cuts:   # 같은 씬이 여러 부분(S#7-1·7-2)으로 설계됐으면 컷 번호를 이어서 다시 매긴다(감수 전에)
        sn = inum(c.get("scene_no") or 0)
        c["scene_no"] = sn   # 'S#7-1' 같은 글자 번호도 숫자로 맞춰 저장(DB는 정수)
        seq[sn] = seq.get(sn, 0) + 1
        c["cut_no"] = seq[sn]
        c["code"] = f"E{epno:02d}-S{sn:02d}-C{seq[sn]:02d}"
    def fix_part(part, verdicts):
        fix_text = json.dumps([{"cut": c, "review": verdicts[(inum(c['scene_no']), inum(c['cut_no']))]} for c in part], ensure_ascii=False)
        scs = {inum(c["scene_no"]) for c in part}
        src = "\n\n".join(b for n, _, b in all_sc if n in scs or n == 0)
        text, _ = claude(dmodel, director_system(ctx), f"감정감수자 의견을 반영해 아래 컷들만 고쳐서 같은 형식으로 다시 주세요.\n{fix_text}\n\n[대본]\n{src}",
                         max_tokens=32000, stage="cut_card", episode_id=ep, note="감독 감수 반영")
        return {(inum(c.get("scene_no") or 0), inum(c.get("cut_no") or 0)): c for c in safe_json(text).get("cuts") or [] if isinstance(c, dict)}

    def review_fix(chunk):   # 이 묶음만 감수하고, 고칠 컷이 있으면 곧바로 고친다
        scs = {inum(c["scene_no"]) for c in chunk}
        src = "\n\n".join(b for n, _, b in all_sc if n in scs or n == 0)
        try:
            rv = review_cuts(ctx, ep, chunk, rmodel, script_text=src)
        except Exception as ex:   # 감수가 깨져도 설계는 살린다(감수는 생략하고 기록)
            log(f"감정감수자 감수 실패(설계는 저장): {ex}")
            return {}, {}, []
        vd = {(inum(r.get("scene_no") or 0), inum(r.get("cut_no") or 0)): r for r in rv.get("cuts") or [] if isinstance(r, dict)}
        fx = [c for c in chunk if (vd.get((inum(c.get("scene_no") or 0), inum(c.get("cut_no") or 0))) or {}).get("verdict") == "fix"]
        fixed_c = {}
        for r in parallel([(lambda part=fx[i:i + 5]: fix_part(part, vd)) for i in range(0, len(fx), 5)], workers=4):
            if isinstance(r, Exception):
                log(f"감독 감수 반영 일부 실패(원래 설계 유지): {r}")
            else:
                fixed_c.update(r)
        return vd, fixed_c, rv.get("lessons") or []

    chunks, cur_c, cur_s = [], [], set()   # 씬 단위로 묶되 한 묶음은 씬 3개·컷 12개 정도까지
    for sn in sorted({inum(c["scene_no"]) for c in cuts}):
        sc_cuts = [c for c in cuts if inum(c["scene_no"]) == sn]
        if cur_c and (len(cur_s) >= 3 or len(cur_c) + len(sc_cuts) > 12):
            chunks.append(cur_c); cur_c, cur_s = [], set()
        cur_c += sc_cuts; cur_s.add(sn)
    if cur_c:
        chunks.append(cur_c)
    verdicts, fixed, lessons = {}, {}, []
    auto_rv = bool(setting(ctx, "generation", "auto_review", False))   # 대표 결정: 감수는 수동(대본 감수·생성 후 감수 버튼). 켜면 예전처럼 설계 중 자동 감수
    if auto_rv:
        progress(f"감정감수자가 컷 {len(cuts)}개를 {len(chunks)}묶음으로 나눠 동시에 감수하고, 고칠 컷은 감독이 바로 고치는 중")
    for r in parallel([(lambda ch=ch: review_fix(ch)) for ch in chunks] if auto_rv else [], workers=min(8, max(1, len(chunks)))):
        if isinstance(r, Exception):
            log(f"감수 묶음 실패(설계는 저장): {r}")
            continue
        verdicts.update(r[0]); fixed.update(r[1]); lessons += r[2]
    fixes = [c for c in cuts if (verdicts.get((inum(c.get("scene_no") or 0), inum(c.get("cut_no") or 0))) or {}).get("verdict") == "fix"]
    for l in lessons:
        try:
            rpc("agent_add_lesson", p_token=TOKEN, p_lesson={**l, "series_id": (ctx.get("series") or {}).get("id"), "sources": ["감정감수자"]})
        except Exception as ex:
            log(f"교훈 기록 실패: {ex}")
    cuts = [{**fixed[(inum(c["scene_no"]), inum(c["cut_no"]))], "scene_no": c["scene_no"], "cut_no": c["cut_no"], "code": c.get("code"),
             "sheet": fixed[(inum(c["scene_no"]), inum(c["cut_no"]))].get("sheet") or c.get("sheet"),
             **({"shot": fixed[(inum(c["scene_no"]), inum(c["cut_no"]))].get("shot") or c["shot"]} if c.get("shot") else {}),
             **({"scene_plan": c["scene_plan"]} if c.get("scene_plan") else {})}
            if (inum(c["scene_no"]), inum(c["cut_no"])) in fixed else c for c in cuts]   # 고친 컷도 번호·코드는 그대로
    # 기본: 화 처음부터 끝까지 컷 연결·손발·몸·카메라 무빙 디테일 다듬기(감수 설정과 상관없이 항상)
    try:
        nfix = continuity_pass(ctx, ep, epno, cuts, all_sc, setting(ctx, "generation", "claude_director" if shot_mode(ctx, ep) else "claude_detailer",
                                                                     "claude-opus-5-5" if shot_mode(ctx, ep) else "claude-sonnet-5-5"),
                               batch=bool(setting(ctx, "generation", "claude_batch", True)) and not auto_rv,
                               edges=scene_edges(ep, {inum(c.get("scene_no") or 0) for c in cuts}) if want_set else None)
        log(f"연결·디테일 다듬기: 컷 {nfix}개 보강")
    except (TaskLost, Retry):
        raise
    except Exception as ex:
        log(f"연결·디테일 다듬기 실패(설계는 저장): {ex}")
    by_scene = {}
    shotm = shot_mode(ctx, ep)
    for c in cuts:
        k = (inum(c.get("scene_no") or 0), inum(c.get("cut_no") or 0))
        r = verdicts.get(k) or {}
        c["review"] = {"verdict": "revised" if r.get("verdict") == "fix" else (r.get("verdict") or ("pass" if verdicts else "skipped")),
                       "issues": (r.get("issues") or []) + [f"[연결 점검] {x}" for x in c.pop("shot_check", None) or []]
                                 + [f"[남은 자동 검사] {x}" for x in c.pop("shot_lint", None) or []], "fix": r.get("fix")}
        c["reference_names"] = has_images(ctx, c.get("reference_names"))
        if shotm:
            shot_fix(c)
        if p.get("auto_go"):   # 대표 지시: 설계부터 영상까지 맡김 → 준비가 끝나면 바로 생성
            c["staging"] = {**(c.get("staging") or {}), "auto_go": True}
        c["prompt"] = tidy_prompt(c.get("prompt"))
        c["seconds"] = max(4, min(15, inum(c.get("seconds"), 10) or 10))
        c["resolution"] = setting(ctx, "generation", "resolution", "480p")
        c["est_usd"] = est_cut_usd(ctx, c["seconds"], c["reference_names"], first=True)
        by_scene.setdefault(k[0], []).append(c)
    n = 0
    guard_mine()   # 저장 직전: 다른 컴퓨터가 다시 맡은 일이면 저장하지 않는다(그쪽 설계를 덮어쓰지 않게)
    for sc, cs in sorted(by_scene.items()):
        n += rpc("agent_save_cuts", p_token=TOKEN, p_episode=ep, p_version=script["id"], p_scene=sc, p_cuts=cs) or 0
    total = sum(c.get("est_usd") or 0 for c in cuts)
    if not want_set and end_state:
        try:
            k = rpc("agent_add_continuity", p_token=TOKEN, p_episode=ep, p_items=end_state, p_source="감독(컷 설계)")
            log(f"연속성 기록 {k}건(이 화가 끝났을 때 상태)")
        except Exception as ex:
            log(f"연속성 기록 실패: {ex}")
    if setting(ctx, "generation", "auto_prep", True):
        for sc in sorted(by_scene):
            rpc("agent_add_task", p_token=TOKEN, p={"kind": "prep_cut", "episode_id": ep, "scene_no": sc, "payload": {}})
    if failed:
        if left:
            raise RuntimeError(f"씬별 결과 — 씬 {len(by_scene)}개는 설계·저장했고, 아래 씬은 감독이 한 번 더 시도한 뒤에도 실패했습니다.\n" + "\n".join(left[:8])
                               + ("\n" + "\n".join(asked) if asked else "")
                               + "\n이렇게 하세요: '작가실에 요청'에 무엇을 바꿀지 적어 보내거나, 다시 시도(실패한 씬만 다시 합니다).")
        notify(f"{epno}화 컷 설계: 씬 {len(by_scene)}개 완료, {len(failed)}개는 감독이 다시 시도", "\n".join(asked + failed[:5]), "warning")
    if not failed:
        notify(f"{epno}화 컷 설계 완료", f"씬 {len(by_scene)}개 · 컷 {n}개 · 감수 수정 {len(fixes)}건\n"
               f"영상 생성 예상 ${total:.2f}. 제작 탭에서 확인하고 생성 승인을 눌러 주세요.")
    return f"씬 {len(by_scene)}개 · 컷 {n}개 설계 (감수 수정 {len(fixes)}건) · 생성 예상 ${total:.2f}" + (f" · 실패 씬 {len(failed)}개는 감독이 한 번 더 시도" if failed else "")


def director_edge_check(t):
    """연결 점검만 다시(대표 기준 1순위 — 화면이 부드럽게 넘어가는가): 이미 설계된 씬의 쇼트를 앞뒤 씬의 실제 쇼트와 함께 이어 본다.
    설계만 된 쇼트는 감독이 고쳐 저장하고(사진 다시 준비), 영상이 있거나 생성 승인된 쇼트는 바꾸지 않고 재제작 승인 요청을 올린다.
    영상 비용은 들지 않는다(Claude만)."""
    ep = t["episode_id"]
    p = t.get("payload") or {}
    ctx = rpc("agent_context", p_token=TOKEN, p_episode=ep)
    script = ctx.get("script") or {}
    e = ctx.get("episode") or {}
    epno = int(e.get("number") or 0)
    all_sc = split_scenes(script.get("content") or "")
    allc = [c for c in rpc("agent_list_cuts", p_token=TOKEN, p_episode=ep) or [] if c.get("status") != "cancelled"]
    plans = {inum(x.get("scene_no") or 0): x.get("plan") or {} for x in rpc("agent_scene_plans", p_token=TOKEN, p_episode=ep) or []}
    nos = {inum(x) for x in p.get("scenes") or [] if inum(x)} or {inum(c.get("scene_no") or 0) for c in allc}
    mine = sorted([c for c in allc if inum(c.get("scene_no") or 0) in nos], key=lambda c: (inum(c.get("scene_no") or 0), inum(c.get("cut_no") or 0)))
    if not mine:
        raise RuntimeError(f"{epno}화 S#{', S#'.join(map(str, sorted(nos)))}에 설계된 쇼트가 없습니다. 먼저 컷 설계를 해 주세요")
    free = lambda c: c.get("status") in ("designed", "failed", "hold") and not c.get("best_take_id")
    own, seen = [], set()
    for c in mine:
        if not free(c):
            continue
        sn = inum(c.get("scene_no") or 0)
        x = {**c, "sheet": _sheet_of(c)}
        if sn not in seen:
            x["scene_plan"] = dict(plans.get(sn) or {})
            seen.add(sn)
        own.append(x)
    locked = [as_readonly(c, plans.get(inum(c.get("scene_no") or 0)), "이 씬의 이미 만든 쇼트") for c in mine if not free(c)]
    if not own:
        return f"{epno}화 S#{', S#'.join(map(str, sorted(nos)))}: 쇼트가 모두 이미 만들어졌거나 승인돼 고칠 설계가 없습니다(이질감이 있으면 편집실 흐름 감수로 확인)"
    edges = scene_edges(ep, nos)
    edges["locked"] = locked
    before = {c["id"]: json.dumps([c.get("prompt"), c.get("frame_first"), c.get("sheet"), c.get("staging")], ensure_ascii=False, sort_keys=True) for c in own}
    plan0 = {c["scene_no"]: json.dumps(c.get("scene_plan") or {}, ensure_ascii=False, sort_keys=True) for c in own if "scene_plan" in c}
    progress(f"감독이 {epno}화 S#{', S#'.join(map(str, sorted(nos)))}를 앞뒤 씬과 이어 보며 부드러운 연결을 점검하는 중"
             + (f" (앞 S#{edges['prev']['scene_no']} 끝 {edges['prev']['final'].get('code')}" if edges.get("prev") else "")
             + (f", 다음 S#{edges['next']['scene_no']} 첫 {edges['next']['first'].get('code')})" if edges.get("next") else (")" if edges.get("prev") else "")))
    continuity_pass(ctx, ep, epno, own, all_sc, setting(ctx, "generation", "claude_director", "claude-opus-5-5"), batch=False, edges=edges)
    changed = []
    guard_mine()
    for c in own:
        if json.dumps([c.get("prompt"), c.get("frame_first"), c.get("sheet"), c.get("staging")], ensure_ascii=False, sort_keys=True) == before.get(c["id"]):
            continue
        rv = c.get("review") if isinstance(c.get("review"), dict) else {}
        rv = {**rv, "issues": (rv.get("issues") or []) + [f"[연결 점검] {x}" for x in c.pop("shot_check", None) or []]
                                                       + [f"[남은 자동 검사] {x}" for x in c.pop("shot_lint", None) or []]}
        rpc("agent_update_cut", p_token=TOKEN, p_id=c["id"], p={
            "prompt": tidy_prompt(c.get("prompt")), "prompt_ko": c.get("prompt_ko") or None, "frame_first": c.get("frame_first") or {},
            "shot_sheet": c.get("sheet") if isinstance(c.get("sheet"), dict) and c.get("sheet") else None,
            "staging": c.get("staging") if isinstance(c.get("staging"), dict) else None, "review": rv, "prep_status": "none"})
        changed.append(c)
    for c in own:
        if "scene_plan" in c and json.dumps(c.get("scene_plan") or {}, ensure_ascii=False, sort_keys=True) != plan0.get(c["scene_no"]):
            try:
                rpc("agent_set_scene_plan", p_token=TOKEN, p_episode=ep, p_scene=c["scene_no"], p_plan=c["scene_plan"])
            except Exception as ex:
                log(f"S#{c['scene_no']} 씬 계획 저장 실패: {ex}")
    for c in changed:   # 첫 장면 사진이 바뀌었을 수 있어 사진·목소리를 다시 준비한다(영상 생성은 대표 승인 뒤)
        rpc("agent_add_task", p_token=TOKEN, p={"kind": "prep_cut", "episode_id": ep, "scene_no": c.get("scene_no"), "cut_id": c["id"], "payload": {"force": True}})
    msg = (f"{epno}화 S#{', S#'.join(map(str, sorted(nos)))} 연결 점검: 쇼트 {len(changed)}개를 앞뒤와 이어지게 고침"
           + (f"({', '.join(c.get('code', '')[-7:] for c in changed[:8])})" if changed else "(고칠 곳 없음)"))
    notify(msg, "고친 쇼트는 장면 사진을 다시 준비합니다. 끝나면 제작 탭에서 생성 승인을 눌러 주세요. 이미 만든 쇼트를 다시 만들어야 하면 재제작 승인 요청으로 올라갑니다", "info")
    return msg


def owner_to_bible(ctx, ep, cut, text):
    """제작이 최우선, 대표 지시가 최우선: 보완 요청 중 '계속 유지할 변경'(인물 생김새·의상 기본값·장소·소품·목소리)은 바이블에도 저장한다.
    이 컷만의 연출(표정·카메라·동작·타이밍)은 바이블에 넣지 않는다. 바이블 변경은 대표 본인의 지시라 바로 적용한다."""
    names = [{"name": b.get("name"), "category": b.get("category")} for b in ctx.get("bible") or []]
    if not names:
        return []
    out, _ = claude("claude-sonnet-5-5", """너는 코디네이터다. 대표가 제작 중 컷에 남긴 수정 요청을 읽고, 바이블(시리즈 고정 설정)에 저장해야 할 '계속 유지할 변경'만 뽑는다.
- 저장: 인물의 생김새·머리·체형·기본 의상·소품·장소의 모습처럼 다른 장면에서도 계속 그래야 하는 것, 그리고 목소리(톤·밝기·나이감·말투).
- 저장 안 함: 이 컷의 표정·동작·카메라·타이밍·대사 연기처럼 이 장면에만 해당하는 연출. 애매하면 저장 안 함.
- name은 아래 바이블 이름 그대로. change는 바이블 묘사에 반영할 한국어 한두 문장(무엇을 어떻게). 목소리면 kind=voice, voice_hint에 원하는 목소리.
답: <json>{"changes": [{"name": "", "kind": "look|voice", "change": "", "voice_hint": ""}]}</json>""",
        json.dumps({"수정 요청": text, "컷": {k: cut.get(k) for k in ("code", "summary", "dialogue", "reference_names")}, "바이블 항목": names}, ensure_ascii=False),
        max_tokens=1500, stage="other", episode_id=ep, note="대표 보완 요청 → 바이블 저장 판단")
    done = []
    for c in (safe_json(out) or {}).get("changes") or []:
        if not isinstance(c, dict) or not c.get("name"):
            continue
        try:
            if c.get("kind") == "voice":
                eid = rpc("agent_bible_owner_change", p_token=TOKEN, p_episode=ep, p_name=c["name"], p_reason="")
                if eid:
                    rpc("agent_add_task", p_token=TOKEN, p={"kind": "voice_cast", "series_id": (ctx.get("series") or {}).get("id"),
                        "payload": {"series_id": (ctx.get("series") or {}).get("id"), "entry_ids": [eid], "redo": True, "auto": True, "force": True,
                                    "hint": (c.get("voice_hint") or c.get("change") or text)[:300]}})
                    done.append(f"{c['name']} 목소리 → {(c.get('voice_hint') or c.get('change') or '')[:60]}")
            elif (c.get("change") or "").strip():
                why = re.sub(r"목소리", "말소리", c["change"].strip())[:300]
                if rpc("agent_bible_owner_change", p_token=TOKEN, p_episode=ep, p_name=c["name"], p_reason=why):
                    done.append(f"{c['name']}: {why[:60]}")
        except Exception as ex:
            log(f"바이블 저장 실패({c.get('name')}): {ex}")
    if done:
        notify("제작 중 대표 지시를 바이블에도 저장", "\n".join(done)[:600])
    return done


def director_revise(t, cut_id):
    cut = rpc("agent_get_cut", p_token=TOKEN, p_id=cut_id)
    ep = cut["episode_id"]
    ctx = rpc("agent_context", p_token=TOKEN, p_episode=ep, p_version=cut.get("script_version_id"))
    fr = (cut.get("fix_request") or "").strip()
    if (t.get("payload") or {}).get("mode") == "ko":
        fr = ""   # 한글판만 만드는 일: 바이블 판단 없음
    if fr and not fr.startswith("[자동 재시도") and not fr.startswith("[연결 점검") and not (t.get("payload") or {}).get("auto_retry") \
            and not (t.get("payload") or {}).get("bible_synced") and not (t.get("payload") or {}).get("edge_fix"):
        try:
            saved = owner_to_bible(ctx, ep, cut, fr)
            if saved:
                log("대표 지시 → 바이블 저장: " + " / ".join(saved))
        except Exception as ex:
            log(f"대표 지시 바이블 저장 판단 실패(컷 수정은 계속): {ex}")
    pmode = (t.get("payload") or {}).get("mode")
    if pmode in ("ko", "from_ko"):
        return prompt_ko_task(t, cut, ctx)
    last = (cut.get("takes") or [{}])[-1] if cut.get("takes") else {}
    pl = t.get("payload") or {}
    # 감독이 끝까지 책임진다(대표 결정 2026-11-30): 감수 뒤 다시 만들기·연결 고치기·재제작은 감독 모델이 직접 고친다(연출 의도를 아는 사람)
    dmodel = setting(ctx, "generation", "claude_fixer" if (pl.get("auto_retry") or pl.get("edge_fix") or pl.get("director_fix")) else "claude_detailer",
                     "claude-sonnet-5-5")   # 비용(12/1): 컷 고치기는 Sonnet 기본(설정 '컷 고치기 모델'에서 Opus로)
    progress(f"감독이 {cut.get('code')} 프롬프트를 고치는 중")
    rng = ((t.get("payload") or {}).get("script_range") or "").strip()   # 대표가 제작 탭에서 대본 범위를 늘리거나 줄임
    head = ("아래 컷 하나를 고쳐서 같은 형식(cuts 배열에 1개)으로 주세요. 이 컷이 맡을 대본 범위를 대표가 새로 정했습니다:\n"
            "dialogue에는 아래 범위의 대사만 대본 원문 그대로(화자: 대사, 괄호 지문 포함) 순서대로 담고, 범위 밖 대사는 넣지 않습니다. "
            "summary·expression_beats·voice_lines·staging·프롬프트·seconds(4~15)도 이 범위에 맞게 다시 씁니다.\n"
            f"[이 컷이 맡을 대본 — 대표가 정함]\n{rng}" if rng else "아래 컷 하나를 고쳐서 같은 형식(cuts 배열에 1개)으로 주세요. 대사는 바꾸지 않습니다.")
    user = f"""{head}
[지금 컷]
{json.dumps({k: cut.get(k) for k in ('scene_no', 'cut_no', 'code', 'scene_heading', 'seconds', 'summary', 'dialogue', 'emotion', 'expression_beats', 'camera', 'staging', 'reference_names', 'prompt', 'shot_sheet')}, ensure_ascii=False)}
(지금 컷의 shot_sheet가 제작 지시서다. 고친 내용은 sheet의 해당 항목과 영어 prompt에 함께 반영하고, sheet 전체를 다시 준다)
[대표 지시 — 최우선. 아래를 빠짐없이 프롬프트에 반영한다. 바이블·감수 의견과 부딪히면 대표 지시를 따른다]
{cut.get('fix_request') or '(없음)'}
[지난 영상 — 검사원이 본 사실과 감독 판정(참고, 대표 지시보다 뒤)]
{json.dumps({k: (last.get('review') or {}).get(k) for k in ('summary', 'inspection', 'director', 'issues', 'fix_for_director')}, ensure_ascii=False)[:6000]}
[고치는 원칙] 씬 비전·이 쇼트의 목적(sheet.purpose)을 지키며 고친다. 결함을 피하려고 얼굴을 화면 가장자리로 자르거나, 동작·감정을 지워 버리거나, 화면을 밋밋하게 만들지 않는다.
얼굴을 숨겨야 하면 역광 실루엣·그림자·초점 밖·뒷모습으로. 손 결함이면 손 하나만 움직이게 하고 카메라 위치·어느 손·손등/손바닥·엄지 방향을 분명히.
[고칠 때는 덧붙이지 말고 다시 쓴다 — 대표 지적 12/2] 지난 프롬프트에 금지를 더 붙이면 다시 만들수록 점수가 떨어졌다(42→38→22).
- 프롬프트를 처음부터 1,000자 안팎으로 다시 쓴다. 꼭 들어가야 하는 것(장소·구도·무빙·시선·표정·행동·앞뒤 연결)만, 하라는 말로. 동작 하나 + 반응, 시간은 처음/중간/끝만.
- 같은 쇼트가 이미 두 번 이상 떨어졌으면 같은 그림을 고치지 말고 목적이 같은 다른 쇼트로 바꾼다: 구도(더 넓게/오버숄더/반응 클로즈업)·각도·누구를 보여 줄지를 바꾸고 sheet도 그에 맞게.
- 손·피부가 크게 나오는 인서트가 안전 검사(nsfw)에 걸렸으면 손을 작게(허리 위 미디엄·소매·소품 중심)나 얼굴 반응으로 바꾼다.
[같은 씬의 다른 컷]
{json.dumps(cut.get('scene_cuts') or [], ensure_ascii=False)}"""
    try:   # 부드러운 연결: 씬 첫·마지막 쇼트면 앞뒤 씬의 실제 화면에 맞춘다(대표 기준 1순위)
        sib = [x for x in rpc("agent_list_cuts", p_token=TOKEN, p_episode=ep, p_scene=cut.get("scene_no")) or [] if x.get("status") != "cancelled"]
        fv, lv = first_visible(sib), final_visible(sib)
        ed = scene_edges(ep, {cut.get("scene_no")})
        ed = {k: v for k, v in ed.items() if (k == "prev" and fv and fv.get("id") == cut_id) or (k == "next" and lv and lv.get("id") == cut_id)}
        if ed:
            user += "\n\n" + edges_text(ed) + ("\n(이 쇼트가 씬의 첫 화면이다: 매치컷이면 맞추는 대상의 화면 위치·크기·시선/고개 방향을 앞 씬 마지막 화면과 같게)" if ed.get("prev") else "") \
                + ("\n(이 쇼트가 씬의 마지막 화면이다: 다음 씬 첫 화면으로 이질감 없이 넘어가게)" if ed.get("next") else "")
    except Exception as ex:
        log(f"앞뒤 씬 화면 불러오기 실패(컷 수정은 계속): {ex}")
    new, why = None, ""
    for attempt in range(2):   # 답이 길어 잘리거나 형식이 깨지면 한 번 더(짧게)
        u = user if attempt == 0 else user + "\n\n[중요] 지난 답이 길이 제한에 잘렸거나 형식이 깨졌다. 설명 없이 <json>{\"cuts\": [컷 1개]}</json> 하나만, voice_lines·expression_beats는 짧게."
        text, _ = claude(dmodel, director_system(ctx), u, max_tokens=32000, stage="cut_card", episode_id=ep,
                         scene_no=cut.get("scene_no"), cut_code=cut.get("code"), note="감독 컷 수정" + (" (다시)" if attempt else ""))
        d = safe_json(text) or {}
        new = (d.get("cuts") or [None])[0] if isinstance(d.get("cuts"), list) else None
        if isinstance(new, dict) and new.get("prompt"):
            break
        why = ("감독 답이 길이 제한에 걸려 중간에 잘렸습니다" if CURRENT.get("last_stop") == "max_tokens"
               else f"감독 답이 정해진 형식(JSON)이 아니었습니다: {(text or '').strip()[:120]!r}")
        log(f"{cut.get('code')} 감독 컷 수정 실패({attempt + 1}/2): {why}")
    if not new or not new.get("prompt"):
        raise RuntimeError(f"감독이 고친 프롬프트를 만들지 못했습니다 — {why} (두 번 시도)")
    new["prompt"] = tidy_prompt(new["prompt"])
    if rng:   # 대표가 정한 범위의 대사가 모두 들어갔는지 확인 — 빠졌으면 한 번 더
        want, got = dlg_texts(rng), dlg_texts(new.get("dialogue") or "")
        lost = [w for w in want if not any(w in g or g in w for g in got)]
        if lost:
            log(f"{cut.get('code')} 범위 대사 {len(lost)}줄 빠짐 → 다시 요청")
            text2, _ = claude(dmodel, director_system(ctx), user + "\n\n[중요] 지난 답에서 범위의 대사가 빠졌다. dialogue에 범위의 대사를 하나도 빠짐없이 원문 그대로 넣는다: "
                              + " / ".join(lost), max_tokens=32000, stage="cut_card", episode_id=ep, scene_no=cut.get("scene_no"), cut_code=cut.get("code"), note="감독 컷 수정 (대사 누락 보완)")
            d2 = safe_json(text2) or {}
            n2 = (d2.get("cuts") or [None])[0] if isinstance(d2.get("cuts"), list) else None
            if isinstance(n2, dict) and n2.get("prompt"):
                got2 = dlg_texts(n2.get("dialogue") or "")
                if len([w for w in want if not any(w in g or g in w for g in got2)]) < len(lost):
                    new = n2
                    new["prompt"] = tidy_prompt(new["prompt"])
    if not new.get("prompt_ko"):
        try:
            new["prompt_ko"] = ko_from_prompt(new["prompt"])
        except Exception as ex:
            log(f"한글 프롬프트 만들기 실패(영어는 그대로): {ex}")
    old_shot = shot_of(cut)
    if old_shot or (shot_mode(ctx, ep) and isinstance(new.get("shot"), dict)):   # 쇼트 방식: 고쳐도 말하기/덮기 정보가 남게
        nsh = {**(old_shot or {}), **(new.get("shot") if isinstance(new.get("shot"), dict) else {})}
        nst = new.get("staging") if isinstance(new.get("staging"), dict) else dict(cut.get("staging") or {})
        tmp = shot_fix({**new, "staging": nst, "shot": nsh, "dialogue": new.get("dialogue") if "dialogue" in new else cut.get("dialogue"),
                        "seconds": new.get("seconds") or cut.get("seconds")})
        new["staging"], new["continue_prev"], new["use_end_frame"] = tmp["staging"], False, tmp["use_end_frame"]
        if tmp["staging"]["shot"]["role"] == "cover":
            new["seconds"] = 4
    refs = has_images(ctx, new.get("reference_names") or cut.get("reference_names"))
    secs = max(4, min(15, int(new.get("seconds") or cut.get("seconds") or 10)))
    then_gen = bool((t.get("payload") or {}).get("then_generate"))   # 대표가 '보완해서 다시 만들기'로 생성까지 맡긴 것
    keep_ok = owner_approved(cut_id)   # 감독이 고치는 사이 대표가 이미 승인했으면 그 승인을 지우지 않는다
    rpc("agent_update_cut", p_token=TOKEN, p_id=cut_id, p={
        "status": "approved" if (then_gen or keep_ok) else "designed", "prompt": new["prompt"], "expression_beats": new.get("expression_beats") or cut.get("expression_beats"), "staging": new.get("staging") if isinstance(new.get("staging"), dict) else None, "camera": new.get("camera") or None, "prompt_ko": new.get("prompt_ko") or None,
        "shot_sheet": new.get("sheet") if isinstance(new.get("sheet"), dict) else (cut.get("shot_sheet") or None),
        "reference_names": refs, "director_note": new.get("director_note"), "est_usd": est_cut_usd(ctx, secs, refs, first=True), "clear_fix": True,
        "voice_lines": new.get("voice_lines") or cut.get("voice_lines") or [], "frame_first": new.get("frame_first") or {"prompt": (cut.get("frame_first") or {}).get("prompt")},
        "frame_last": new.get("frame_last") or {}, "use_end_frame": bool(new.get("use_end_frame")), "continue_prev": bool(new.get("continue_prev")), "prep_status": "none",
        "review": {"verdict": "revised", "issues": [], "fix": "대표 요청·영상 감수 반영"},
        **({"dialogue": new.get("dialogue") or "", "seconds": secs, "summary": new.get("summary") or None, "emotion": new.get("emotion") or None} if rng else {})})
    if setting(ctx, "generation", "auto_prep", True):
        rpc("agent_add_task", p_token=TOKEN, p={"kind": "prep_cut", "episode_id": ep, "scene_no": cut.get("scene_no"), "cut_id": cut_id,
                                               "payload": {"force": True, "auto_retry": bool((t.get("payload") or {}).get("auto_retry"))}})
    if then_gen:
        notify(f"{cut.get('code')} 보완 완료 → 다시 만드는 중", "대표 보완 내용을 반영해 프롬프트를 고쳤고, 바로 영상을 다시 만듭니다", "info")
    elif (t.get("payload") or {}).get("auto_retry"):
        notify(f"{cut.get('code')} 자동 재시도", "감수 불합격이라 감독이 고쳤고, 사진·목소리를 다시 준비한 뒤 자동으로 다시 생성합니다", "info")
    else:
        notify(f"{cut.get('code')} 수정 완료", "사진·목소리를 다시 준비한 뒤 제작 탭에서 생성 승인을 눌러 주세요")
    return f"{cut.get('code')} 프롬프트 수정"


# ---------------- 저장소(Supabase) 올리기·받기: 출입증을 받아 정해진 파일만
def sb_headers(extra=None):
    h = {"apikey": KEY}
    if not KEY.startswith("sb_"):
        h["Authorization"] = "Bearer " + KEY
    h.update(extra or {})
    return h


def storage_upload(path, local, ctype):
    rpc("agent_storage_grant", p_token=TOKEN, p_bucket="takes", p_path=path, p_mode="write")
    with open(local, "rb") as f:
        data = f.read()
    req = urllib.request.Request(f"{URL}/storage/v1/object/takes/{path}", data=data, method="POST",
                                 headers=sb_headers({"Content-Type": ctype, "x-upsert": "false", "cache-control": "3600"}))
    try:
        with urllib.request.urlopen(req, timeout=300) as r:
            r.read()
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"저장소 올리기 실패 {e.code}: {e.read()[:200]!r}") from None
    return path


PART_MB = 45   # 저장소 한 파일 한도 50MB(12/16 확인) — 큰 파일은 45MB씩 나눠 올리고 대시보드가 받을 때 다시 붙인다


def storage_upload_parts(path, local, ctype):
    """큰 파일을 45MB 조각으로 나눠 올린다 → {"name","size","type","parts":[경로…]}. 작은 파일은 조각 1개."""
    size, parts, i = os.path.getsize(local), [], 0
    with open(local, "rb") as f:
        while True:
            data = f.read(PART_MB * 1024 * 1024)
            if not data and parts:
                break
            i += 1
            pp = f"{path}.part{i:03d}"
            rpc("agent_storage_grant", p_token=TOKEN, p_bucket="takes", p_path=pp, p_mode="write")
            req = urllib.request.Request(f"{URL}/storage/v1/object/takes/{pp}", data=data, method="POST",
                                         headers=sb_headers({"Content-Type": "application/octet-stream", "x-upsert": "false", "cache-control": "3600"}))   # 덮어쓰기(upsert)는 에이전트 권한 밖(12/16 403)
            for attempt in range(3):
                try:
                    with urllib.request.urlopen(req, timeout=600) as r:
                        r.read()
                    break
                except urllib.error.HTTPError as e:
                    raise RuntimeError(f"저장소 올리기 실패 {e.code}: {e.read()[:200]!r}") from None
                except Exception:
                    if attempt == 2:
                        raise
                    time.sleep(5)
            parts.append(pp)
            if not data:
                break
    return {"name": os.path.basename(local), "size": size, "type": ctype, "parts": parts}


def storage_signed_url(bucket, path, seconds=3600):
    rpc("agent_storage_grant", p_token=TOKEN, p_bucket=bucket, p_path=path, p_mode="read")
    code, data = http_json(f"{URL}/storage/v1/object/sign/{bucket}/{path}", sb_headers({"Content-Type": "application/json"}),
                           "POST", {"expiresIn": seconds}, timeout=30)
    if code != 200 or not (data or {}).get("signedURL"):
        raise RuntimeError(f"사진 주소 만들기 실패 {code}: {data}")
    return f"{URL}/storage/v1{data['signedURL']}"


def fetch_to(url, dest, headers=None):
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    req = urllib.request.Request(url, headers=headers or {"User-Agent": "nyx-agent"})
    tmp = f"{dest}.{uuid.uuid4().hex[:6]}.part"   # 여러 줄이 같은 파일을 동시에 받아도 서로 덮어쓰지 않게
    with urllib.request.urlopen(req, timeout=600) as r, open(tmp, "wb") as f:
        shutil.copyfileobj(r, f, 1024 * 1024)
    os.replace(tmp, dest)
    return dest


# ---------------- ffmpeg (uv로 자동 준비, 관리자 권한 불필요)
FFMPEG = {"path": None}
FFMPEG_LOCK = threading.Lock()


def uv_path():
    cands = [shutil.which("uv"), os.path.expanduser("~/.local/bin/uv"), os.path.expanduser("~/.local/bin/uv.exe"),
             os.path.join(os.environ.get("USERPROFILE", ""), ".local", "bin", "uv.exe"), "/opt/homebrew/bin/uv", "/usr/local/bin/uv"]
    return next((c for c in cands if c and os.path.exists(c)), None)


def ffmpeg():
    if FFMPEG["path"] and os.path.exists(FFMPEG["path"]):
        return FFMPEG["path"]
    with FFMPEG_LOCK:   # 처음 준비는 한 줄만(11개 줄이 동시에 내려받던 문제)
        return _ffmpeg_setup()


def _ffmpeg_setup():
    if FFMPEG["path"] and os.path.exists(FFMPEG["path"]):
        return FFMPEG["path"]
    p = shutil.which("ffmpeg")
    if not p:
        cache = os.path.join(HOME, "ffmpeg.json")
        try:
            with open(cache, encoding="utf-8") as f:
                p = json.load(f).get("path")
        except Exception:
            p = None
        if not p or not os.path.exists(p):
            uv = uv_path()
            if not uv:
                raise RuntimeError("영상 도구(ffmpeg)를 준비할 uv를 찾지 못했습니다")
            progress("영상 도구(ffmpeg)를 처음 한 번 준비하는 중")
            out = subprocess.run([uv, "run", "--no-project", "--python", "3.12", "--with", "imageio-ffmpeg", "python", "-c",
                                  "import imageio_ffmpeg as m; print(m.get_ffmpeg_exe())"],
                                 capture_output=True, text=True, timeout=900)
            p = (out.stdout or "").strip().splitlines()[-1] if out.stdout.strip() else None
            if not p or not os.path.exists(p):
                raise RuntimeError(f"ffmpeg 준비 실패: {(out.stderr or '')[-300:]}")
            with open(cache, "w", encoding="utf-8") as f:
                json.dump({"path": p}, f)
    FFMPEG["path"] = p
    return p


def ff(*args):
    r = subprocess.run([ffmpeg(), "-hide_banner", "-loglevel", "error", "-y", *args], capture_output=True, text=True, timeout=600)
    if r.returncode != 0:
        raise RuntimeError(f"ffmpeg 실패: {(r.stderr or '')[-300:]}")


def ff_long(*args, timeout=7200):
    """오래 걸리는 ffmpeg(업스케일 등): 2시간까지 기다린다."""
    r = subprocess.run([ffmpeg(), "-hide_banner", "-loglevel", "error", "-y", *args], capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0:
        raise RuntimeError(f"ffmpeg 실패: {(r.stderr or '')[-300:]}")


def media_secs(src):
    """소리·영상 파일 길이(초). 못 읽으면 0."""
    r = subprocess.run([ffmpeg(), "-hide_banner", "-i", src], capture_output=True, timeout=60)   # 바이트로(윈도우 한글 경로·글자 인코딩)
    m = re.search(r"Duration:\s*(\d+):(\d+):([\d.]+)", (r.stderr or b"").decode("utf-8", "replace"))
    return round(int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3)), 2) if m else 0.0


def has_audio(src):
    """소리 줄이 있는가: 실제로 소리를 0.2초 풀어 보고 판단한다.
    예전엔 ffmpeg 안내 글에서 'Audio:'를 찾았는데, 윈도우(한글 경로·콘솔 글자 인코딩)에서 늘 '없음'으로 나와
    편집 완성본의 대사·현장음이 모두 빠지고 보관 때 대사 파일도 만들어지지 않았다(2026-11-30 1화 미리보기)."""
    try:
        r = subprocess.run([ffmpeg(), "-hide_banner", "-loglevel", "error", "-i", src, "-map", "0:a:0", "-t", "0.2", "-f", "null", "-"],
                           capture_output=True, timeout=60)
        if r.returncode == 0:
            return True
    except Exception:
        pass
    try:   # 예비: 안내 글을 바이트로 받아 글자 인코딩과 상관없이 찾는다
        r = subprocess.run([ffmpeg(), "-hide_banner", "-i", src], capture_output=True, timeout=60)
        return b"Audio:" in (r.stderr or b"")
    except Exception:
        return False


def split_streams(src, video_out, audio_out):
    """원본을 영상(무음)과 대사·현장음(wav)으로 나눈다."""
    os.makedirs(os.path.dirname(video_out), exist_ok=True)
    ff("-i", src, "-an", "-c:v", "copy", video_out)
    if has_audio(src):
        os.makedirs(os.path.dirname(audio_out), exist_ok=True)
        ff("-i", src, "-vn", "-ac", "2", "-ar", "48000", "-c:a", "pcm_s16le", audio_out)
        return True
    return False


# ---------------- 씬 폴더: 집 윈도우(OneDrive) 또는 이 컴퓨터
def safe(s, n=40):
    s = re.sub(r'[\\/:*?"<>|\r\n\t]+', " ", str(s or "")).strip()
    return re.sub(r"\s+", " ", s)[:n].strip() or "제목없음"


def local_root(settings_value):
    st = settings_value or {}
    if PLATFORM == "windows":
        raw = st.get("windows_folder") or r"%OneDrive%\NYX"
        if "%OneDrive%" in raw and not os.environ.get("OneDrive"):
            raw = raw.replace("%OneDrive%", os.environ.get("USERPROFILE", os.path.expanduser("~")))
        root = os.path.expandvars(raw)
    else:
        root = os.path.expanduser(st.get("mac_folder") or "~/Movies/NYX")
    os.makedirs(root, exist_ok=True)
    return root


SUB = {"video": "01_영상(무음)", "voice": "02_대사·현장음", "bgm": "03_배경음악", "original": "04_원본(소리포함)"}


def scene_dir(root, take):
    e, c = take.get("episode") or {}, take.get("cut") or {}
    heading = (take.get("package") or {}).get("heading") or c.get("scene_heading") or ""
    place = heading.split("|")[2] if heading.count("|") >= 2 else heading
    d = os.path.join(root, safe(take.get("series_title") or "시리즈"), f"EP{int(e.get('number') or 0):02d}_{safe(e.get('title'), 30)}",
                     f"S{int(c.get('scene_no') or 0):02d}_{safe(place, 30)}")
    for s in SUB.values():
        os.makedirs(os.path.join(d, s), exist_ok=True)
    return d


SCENE_INFO_LOCK = threading.Lock()


def write_scene_info(d, take, files):
    """씬정보.json 갱신. 여러 영상 줄이 같은 씬을 동시에 끝내도 서로 지우지 않게 잠그고, 임시 파일로 쓴 뒤 바꿔 넣는다."""
    try:
        with SCENE_INFO_LOCK:
            _write_scene_info(d, take, files)
    except OSError as ex:   # OneDrive가 잠깐 잡고 있는 등: 기록만 남기고 작업은 계속
        log(f"씬정보.json 쓰기 실패(영상은 저장됨): {ex}")


def _write_scene_info(d, take, files):
    path = os.path.join(d, "씬정보.json")
    try:
        with open(path, encoding="utf-8") as f:
            info = json.load(f)
    except Exception:
        info = {"cuts": {}}
    c = take.get("cut") or {}
    info["scene"] = c.get("scene_heading")
    info["updated_at"] = datetime.now().isoformat(timespec="seconds")
    info["folders"] = {"영상(무음)": SUB["video"], "대사·현장음": SUB["voice"], "배경음악": SUB["bgm"], "원본": SUB["original"]}
    entry = info["cuts"].setdefault(c.get("code") or str(c.get("cut_no")), {})
    entry.update({"cut_no": c.get("cut_no"), "seconds": c.get("seconds"), "summary": c.get("summary"), "dialogue": c.get("dialogue")})
    tk = entry.setdefault(f"take_{take.get('take_no')}", {})
    tk.update({**files, "verdict": take.get("verdict"), "score": take.get("score")})
    tmp = f"{path}.{uuid.uuid4().hex[:6]}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(info, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def save_local_package(take, src_mp4):
    """원본을 씬 폴더에 넣고 영상(무음)·대사·현장음으로 나눠 저장한다."""
    settings = (rpc("agent_context", p_token=TOKEN, p_episode=(take.get("cut") or {}).get("episode_id")) or {}).get("settings") or {}
    d = scene_dir(local_root(settings.get("storage")), take)
    c = take.get("cut") or {}
    name = f"C{int(c.get('cut_no') or 0):02d}_t{take.get('take_no')}"
    if os.path.exists(os.path.join(d, SUB["original"], name + ".mp4")) and not os.path.abspath(src_mp4).startswith(os.path.abspath(d)):
        name += f"_{str(take.get('id') or uuid.uuid4().hex)[:6]}"   # 같은 화를 처음부터 다시 만들 때 예전 파일을 덮어쓰지 않는다
    orig = os.path.join(d, SUB["original"], name + ".mp4")
    if os.path.abspath(src_mp4) != os.path.abspath(orig):
        shutil.copyfile(src_mp4, orig)
    vid, wav = os.path.join(d, SUB["video"], name + ".mp4"), os.path.join(d, SUB["voice"], name + ".wav")
    got_audio = split_streams(orig, vid, wav)
    files = {"folder": d, "original": orig, "video": vid, "voice": wav if got_audio else None}
    write_scene_info(d, take, {k: os.path.basename(v) for k, v in files.items() if v and k != "folder"})
    rpc("agent_save_package", p_token=TOKEN, p_episode=c.get("episode_id"), p_scene=c.get("scene_no"), p={"folder": {PLATFORM: d}})
    return files


# ---------------- Higgsfield (Seedance)
HF_CRED = {"at": 0.0, "cred": None}


def hf_auth_headers():
    if time.time() - HF_CRED["at"] > 300 or not HF_CRED["cred"]:   # 5분마다만 키를 다시 읽는다(상태 확인마다 DB를 부르던 것)
        HF_CRED.update(cred=higgsfield_cred(secrets("higgsfield_key_id", "higgsfield_key_secret")), at=time.time())
    cred = HF_CRED["cred"]
    if not cred:
        raise RuntimeError("Higgsfield 키가 없습니다. 대시보드 설정 → API 키에서 넣어 주세요")
    scheme = "key"
    try:
        with open(os.path.join(HOME, "hf_auth.json"), encoding="utf-8") as f:
            scheme = json.load(f).get("scheme", "key")
    except Exception:
        pass
    if scheme == "legacy":
        return {"hf-api-key": cred[0], "hf-secret": cred[1]}
    return {"Authorization": f"Key {cred[0]}:{cred[1]}"}


def find_video_url(d):
    """완료 응답에서 영상 주소를 찾는다(구조가 조금 달라도)."""
    if isinstance(d, dict):
        v = d.get("video")
        if isinstance(v, dict) and isinstance(v.get("url"), str):
            return v["url"]
        if isinstance(v, str) and v.startswith("http"):
            return v
        for k in ("videos", "outputs", "output", "result", "results", "data"):
            if k in d:
                u = find_video_url(d[k])
                if u:
                    return u
        for val in d.values():
            u = find_video_url(val)
            if u:
                return u
    elif isinstance(d, list):
        for x in d:
            u = find_video_url(x)
            if u:
                return u
    elif isinstance(d, str) and d.startswith("http") and re.search(r"\.(mp4|mov)(\?|$)", d):
        return d
    return None


# ---------------- 컷 설계 ②③: 대사 미리 듣기(ElevenLabs) · 장면 사진(첫·끝) · 감수
def audio_curve(path, step=0.25):
    """소리를 초 단위 숫자로: 구간마다 크기(dBFS)와 높낮이(Hz). Claude는 소리를 못 들으니 이것으로 판단한다."""
    import array
    import math
    r = subprocess.run([ffmpeg(), "-hide_banner", "-loglevel", "error", "-i", path, "-ac", "1", "-ar", "8000", "-f", "s16le", "-"],
                       capture_output=True, timeout=300)
    pcm = array.array("h", r.stdout[: len(r.stdout) // 2 * 2])
    sr, n = 8000, int(8000 * step)
    out = []
    for i in range(0, max(0, len(pcm) - n), n):
        seg = pcm[i:i + n]
        rms = math.sqrt(sum(x * x for x in seg) / n) or 1e-9
        db = round(20 * math.log10(rms / 32768), 1)
        hz = None
        if db > -40:   # 소리가 있을 때만 높낮이(자기상관)
            w = seg[:320]
            best, lag_best = 0.0, 0
            e0 = sum(x * x for x in w) or 1
            for lag in range(20, 160):      # 50~400Hz
                c = sum(w[j] * w[j + lag] for j in range(0, len(w) - lag))
                if c > best:
                    best, lag_best = c, lag
            if lag_best and best / e0 > 0.3:
                hz = round(sr / lag_best)
        out.append({"t": round(i / sr, 2), "db": db, "hz": hz})
    return out


def curve_summary(curve):
    """감수용 요약: 1초 단위 평균 크기·높낮이와 전체 범위."""
    if not curve:
        return {}
    secs = {}
    for p in curve:
        secs.setdefault(int(p["t"]), []).append(p)
    rows = []
    for s, ps in sorted(secs.items()):
        dbs = [p["db"] for p in ps]
        hzs = [p["hz"] for p in ps if p["hz"]]
        rows.append({"s": s, "db": round(sum(dbs) / len(dbs), 1), "hz": round(sum(hzs) / len(hzs)) if hzs else None})
    voiced = [p for p in curve if p["db"] > -40]
    hz_all = [p["hz"] for p in voiced if p["hz"]]
    return {"per_second": rows, "loud_max": max(p["db"] for p in curve), "voiced_ratio": round(len(voiced) / len(curve), 2),
            "pitch_median": sorted(hz_all)[len(hz_all) // 2] if hz_all else None, "pitch_range": [min(hz_all), max(hz_all)] if hz_all else None}


def parse_dialogue(dialogue):
    out = []
    for line in str(dialogue or "").splitlines():
        m = re.match(r"\s*([^:：]{1,15})[:：]\s*(.+)", line)
        if not m:
            continue
        spk, rest = m.group(1).strip(), m.group(2).strip()
        direction = " ".join(re.findall(r"\(([^)]*)\)", rest))
        text = re.sub(r"\([^)]*\)", "", rest).strip()
        if text:
            out.append({"speaker": spk, "text": text, "direction": direction, "tags": ""})
    return out


def voice_for(ctx, speaker):
    """대사의 말한 사람 → 바이블 목소리. 이름이 정확히 같은 인물을 먼저 찾고, 없을 때만 앞부분이 같은 이름을 쓴다
    ('민지' 대사에 '민' 목소리가, 이름 없는 대사에 첫 인물 목소리가 붙던 문제)."""
    speaker = (speaker or "").strip()
    if not speaker:
        return None, None
    chars = [b for b in ctx.get("bible") or [] if b.get("category") in ("character", "voice")]
    base_of = lambda b: re.sub(r"\s*\(.*?\)\s*", "", b.get("name") or "").strip()
    exact = [b for b in chars if speaker in (b.get("name"), base_of(b))]
    loose = [b for b in chars if base_of(b) and (speaker.startswith(base_of(b)) or base_of(b).startswith(speaker))]
    for b in exact or (loose if len(loose) == 1 else []):
        if b.get("voice_id"):
            return b["voice_id"], b.get("name")
        twin = bible_entry(ctx, b.get("same_as")) if b.get("same_as") else None   # 동일인의 목소리를 물려받음
        if twin and twin.get("voice_id"):
            return twin["voice_id"], b.get("name")
    return None, None


_EL_VOICES = {"list": None, "at": 0}


_VCLONE_LOCK = threading.Lock()


def clone_voice(ep, speaker):
    """바이블 인물 카드에 저장된 '영상 속 목소리'(voice_path)를 ElevenLabs에 복제해 voice_id로 쓴다(대표 결정 12/1).
    이미 같은 파일로 복제했으면 그대로. 대표가 다른 컷 목소리로 바꾸면 다시 복제(옛 복제 목소리는 지움). 없으면 (None, None)."""
    info = rpc("agent_voice_of", p_token=TOKEN, p_episode=ep, p_name=speaker) or {}
    vp, vid = info.get("voice_path") or "", info.get("voice_id")
    if not vp.startswith("takes:"):
        return (vid, info.get("name")) if vid else (None, None)
    if vid and info.get("voice_src") == vp:
        return vid, info.get("name")
    with _VCLONE_LOCK:
        info = rpc("agent_voice_of", p_token=TOKEN, p_episode=ep, p_name=speaker) or {}
        if info.get("voice_id") and info.get("voice_src") == vp:
            return info["voice_id"], info.get("name")
        work = os.path.join(HOME, "work", f"vc_{uuid.uuid4().hex[:6]}")
        os.makedirs(work, exist_ok=True)
        try:
            src = os.path.join(work, "a.m4a")
            fetch_to(storage_signed_url("takes", vp[6:], 600), src)
            mp3 = os.path.join(work, "a.mp3")
            ff("-i", src, "-vn", "-ac", "1", "-ar", "44100", "-b:a", "128k", mp3)
            if media_secs(mp3) < 1.0:
                raise RuntimeError("바이블 목소리 파일이 너무 짧습니다(1초 미만)")
            name = f"NYX {info.get('name') or speaker}"
            try:   # 같은 인물의 옛 복제 목소리는 지운다(ElevenLabs 목소리 칸 수 제한)
                for v in (el_json("/v1/voices", method="GET", timeout=30) or {}).get("voices") or []:
                    if v.get("name") == name and v.get("voice_id"):
                        el_json(f"/v1/voices/{v['voice_id']}", method="DELETE", timeout=30)
            except Exception as ex:
                log(f"옛 복제 목소리 지우기 실패(계속): {ex}")
            boundary = "----nyx" + uuid.uuid4().hex
            part = lambda k, v: f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
            with open(mp3, "rb") as f:
                data = f.read()
            body = part("name", name) + part("remove_background_noise", "true") + \
                part("description", f"{info.get('name') or speaker} — Seedance 영상 속 목소리 복제(NYX WHITE DIRECTOR)") + \
                (f'--{boundary}\r\nContent-Disposition: form-data; name="files"; filename="voice.mp3"\r\nContent-Type: audio/mpeg\r\n\r\n').encode() + \
                data + f"\r\n--{boundary}--\r\n".encode()
            req = urllib.request.Request("https://api.elevenlabs.io/v1/voices/add", data=body, method="POST",
                                         headers={"xi-api-key": el_key(), "Content-Type": f"multipart/form-data; boundary={boundary}"})
            try:
                with urllib.request.urlopen(req, timeout=180) as r:
                    new = (json.loads(r.read()) or {}).get("voice_id")
            except urllib.error.HTTPError as e:
                raise RuntimeError(f"목소리 복제 실패 {e.code}: {e.read()[:200]!r}") from None
            if not new:
                raise RuntimeError("목소리 복제 결과에 voice_id가 없습니다")
            rpc("agent_voice_set", p_token=TOKEN, p_root=info["root"], p_voice_id=new, p_src=vp)
            _EL_VOICES["list"] = None
            log(f"{info.get('name')} 목소리 복제 완료 ({new})")
            return new, info.get("name")
        finally:
            shutil.rmtree(work, ignore_errors=True)




def recommend_voice(ctx, speaker):
    """바이블에 목소리가 아직 없는 인물 → ElevenLabs 기본 목소리 중 성별·나이가 맞는 것을 추천해 임시로 쓴다.
    같은 인물은 언제나 같은 목소리(이름으로 고정 선택) → 컷마다 목소리가 바뀌지 않는다. 바이블 확정은 대표가 한다."""
    if time.time() - _EL_VOICES["at"] > 3600 or not _EL_VOICES["list"]:
        data = el_json("/v1/voices", method="GET", timeout=30) or {}
        _EL_VOICES["list"] = [v for v in (data.get("voices") or []) if v.get("voice_id") and v.get("category") in ("premade", "professional", "generated", "cloned", None)]
        _EL_VOICES["at"] = time.time()
    voices = sorted(_EL_VOICES["list"] or [], key=lambda v: v["voice_id"])
    if not voices:
        return None, None
    b = bible_entry(ctx, speaker) or {}
    txt = " ".join(str(b.get(k) or "") for k in ("name", "description", "details", "prompt_en")) + " " + speaker
    fem = len(re.findall(r"여자|여성|소녀|그녀|언니|누나|엄마|어머니|할머니|아가씨|female|woman|girl|\bshe\b|\bher\b", txt, re.I))
    mal = len(re.findall(r"남자|남성|소년|그는|오빠|형|아빠|아버지|할아버지|아저씨|\bmale\b|\bman\b|\bboy\b|\bhe\b|\bhis\b", txt, re.I))
    gender = "female" if fem > mal else "male" if mal > fem else None
    age = "young"   # 대표 기본값: 모든 인물은 젊은 목소리
    lab = lambda v: {k: str(v2).lower().replace(" ", "_") for k, v2 in (v.get("labels") or {}).items()}
    pool = [v for v in voices if not gender or lab(v).get("gender") == gender] or voices
    pool = [v for v in pool if not age or lab(v).get("age") == age] or pool
    import hashlib
    v = pool[int(hashlib.md5((b.get("name") or speaker).encode()).hexdigest(), 16) % len(pool)]
    return v["voice_id"], v.get("name")


def tts_line(voice_id, text, tags, model):
    key = el_key()
    body = {"text": (tags + " " if tags else "") + text, "model_id": model or "eleven_v3"}
    req = urllib.request.Request(f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}?output_format=mp3_44100_128",
                                 data=json.dumps(body).encode(), method="POST",
                                 headers={"xi-api-key": key, "Content-Type": "application/json", "Accept": "audio/mpeg"})
    try:
        with urllib.request.urlopen(req, timeout=180) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"목소리 만들기 실패 {e.code}: {e.read()[:200]!r}") from None


def el_music(prompt, seconds, model="music_v2"):
    """ElevenLabs Music: 가사 없는 배경음악(mp3)을 만든다. 길이 3~600초."""
    if not model or model == "music_v1":   # music_v1은 2027-01-31 ElevenLabs에서 없어짐(대표 결정 12/11: v2로 연결)
        model = "music_v2"
    body = {"prompt": prompt[:2000], "music_length_ms": int(max(3, min(600, seconds)) * 1000), "model_id": model,
            "force_instrumental": True}
    req = urllib.request.Request("https://api.elevenlabs.io/v1/music?output_format=mp3_44100_128", data=json.dumps(body).encode(), method="POST",
                                 headers={"xi-api-key": el_key(), "Content-Type": "application/json", "Accept": "audio/mpeg"})
    try:
        with urllib.request.urlopen(req, timeout=600) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"배경음악 만들기 실패 {e.code}: {e.read()[:300]!r}") from None


def el_sts(path, voice_id, model="eleven_multilingual_sts_v2"):
    """ElevenLabs 목소리 바꾸기(speech-to-speech): 타이밍·감정은 그대로 두고 음색만 바이블 인물 목소리로."""
    boundary = "----nyx" + uuid.uuid4().hex
    with open(path, "rb") as f:
        data = f.read()
    body = (f'--{boundary}\r\nContent-Disposition: form-data; name="model_id"\r\n\r\n{model}\r\n').encode() + \
        (f'--{boundary}\r\nContent-Disposition: form-data; name="audio"; filename="a.wav"\r\nContent-Type: audio/wav\r\n\r\n').encode() + data + f"\r\n--{boundary}--\r\n".encode()
    req = urllib.request.Request(f"https://api.elevenlabs.io/v1/speech-to-speech/{voice_id}?output_format=mp3_44100_128", data=body, method="POST",
                                 headers={"xi-api-key": el_key(), "Content-Type": f"multipart/form-data; boundary={boundary}"})
    try:
        with urllib.request.urlopen(req, timeout=300) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"목소리 바꾸기 실패 {e.code}: {e.read()[:200]!r}") from None


def el_isolate(path):
    """ElevenLabs Voice Isolator: 소리 파일에서 말소리만 남긴다(배경·효과음 제거) → 소리 바이트."""
    boundary = "----nyx" + uuid.uuid4().hex
    with open(path, "rb") as f:
        data = f.read()
    body = (f'--{boundary}\r\nContent-Disposition: form-data; name="audio"; filename="a.wav"\r\nContent-Type: audio/wav\r\n\r\n').encode() + data + f"\r\n--{boundary}--\r\n".encode()
    req = urllib.request.Request("https://api.elevenlabs.io/v1/audio-isolation", data=body, method="POST",
                                 headers={"xi-api-key": el_key(), "Content-Type": f"multipart/form-data; boundary={boundary}"})
    try:
        with urllib.request.urlopen(req, timeout=600) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"대사 분리 실패 {e.code}: {e.read()[:200]!r}") from None


def split_voice_sfx(src, work, label=""):
    """컷 소리 → (대사.wav, 효과음·현장음.wav). 소리가 없으면 None.
    대사 = ElevenLabs Voice Isolator(말소리만 다시 만들어 줌 — 원본과 파형이 달라 빼기는 안 됨, 12/16 확인: 최적 배율 0.085·남는 소리 그대로).
    효과음·현장음 = 원래 소리에서 대사가 나오는 동안만 크게 줄인 것(사이드체인). 대사 없는 구간의 효과음은 그대로."""
    if not has_audio(src):
        return None
    key = hashlib.sha1((os.path.abspath(src) + str(os.path.getsize(src))).encode()).hexdigest()[:12]
    work = os.path.join(HOME, "work", "iso_cache")   # 같은 원본은 다시 나누지 않는다(다시 내보내도 비용 없음)
    os.makedirs(work, exist_ok=True)
    out_v, out_s = os.path.join(work, f"iso_{key}_v.wav"), os.path.join(work, f"iso_{key}_s3.wav")
    if os.path.exists(out_v) and os.path.exists(out_s):
        return out_v, out_s
    orig = os.path.join(work, f"iso_{key}_o.wav")
    ff("-i", src, "-vn", "-ac", "2", "-ar", "48000", "-c:a", "pcm_s16le", orig)
    dur = media_secs(orig) or 1
    if not os.path.exists(out_v):
        raw = os.path.join(work, f"iso_{key}_raw")
        with open(raw, "wb") as f:
            f.write(el_isolate(orig))
        log_cost("audio", "elevenlabs", "audio-isolation", {"seconds": round(dur, 2)}, outcome="success", note=f"대사·효과음 나누기 {label}")
        ff("-i", raw, "-ac", "2", "-ar", "48000", "-af", f"apad,atrim=end={dur:.3f}", "-c:a", "pcm_s16le", out_v)
        try:
            os.remove(raw)
        except OSError:
            pass
    ff("-i", orig, "-i", out_v, "-filter_complex",
       "[1:a]aformat=channel_layouts=stereo,volume=2[sc];[0:a][sc]sidechaincompress=threshold=0.015:ratio=20:attack=10:release=250:makeup=1[o]",
       "-map", "[o]", "-c:a", "pcm_s16le", out_s)
    try:
        os.remove(orig)
    except OSError:
        pass
    return out_v, out_s


def media_info(src):
    """파일 실제 정보: {'fps': 24.0, 'rate': 48000, 'ch': 2}(없는 항목은 빠짐). ffmpeg 안내 글을 바이트로 읽는다(윈도우 한글 경로)."""
    r = subprocess.run([ffmpeg(), "-hide_banner", "-i", src], capture_output=True, timeout=60)
    t = (r.stderr or b"").decode("utf-8", "replace")
    out = {}
    m = re.search(r"Video:.*?(\d+(?:\.\d+)?) fps", t)
    if m:
        out["fps"] = float(m.group(1))
    m = re.search(r"Audio:.*?(\d+) Hz, ([^,\n]+)", t)
    if m:
        out["rate"] = int(m.group(1))
        lay = m.group(2).strip()
        mc = re.match(r"(\d+) channels", lay)
        out["ch"] = int(mc.group(1)) if mc else {"mono": 1, "stereo": 2}.get(lay.split("(")[0], 0)
    return out


XML_SAFE = re.compile(r"[^A-Za-z0-9_\-]")


def xml_safe(nm):
    """소스 폴더·파일 이름: 영문·숫자·-·_ 만(12/22 대표 규칙 — 프리미어 다시 연결 오류 방지). 나머지 글자는 _로."""
    base, ext = os.path.splitext(nm)
    return (re.sub(r"_+", "_", XML_SAFE.sub("_", base)).strip("_") or "file") + re.sub(r"[^A-Za-z0-9.]", "", ext)


def verify_edit_xml(xml_path, root):
    """압축 전 확인(12/22 대표 규칙 5): XML에 적힌 파일이 모두 폴더에 있는지, 소리는 48kHz·스테레오인지, 영상 fps·채널·샘플레이트가 XML과 같은지.
    문제 목록을 돌려준다(비었으면 통과)."""
    import urllib.parse
    import xml.etree.ElementTree as ET
    probs = []
    tree = ET.parse(xml_path)
    rootabs = os.path.abspath(root)
    seen = set()
    for f in tree.iter("file"):
        pu = f.findtext("pathurl")
        if not pu:
            continue
        p_ = urllib.parse.unquote(pu.replace("file://localhost", ""))
        if re.match(r"^/[A-Za-z]:/", p_):
            p_ = p_[1:]
        p_ = os.path.normpath(p_)
        if p_ in seen:
            continue
        seen.add(p_)
        nm = os.path.basename(p_)
        if not os.path.exists(p_):
            probs.append(f"{nm}: XML에 있는데 폴더에 없음")
            continue
        rel = os.path.relpath(os.path.abspath(p_), rootabs).replace("\\", "/")
        if rel.startswith(".."):
            probs.append(f"{nm}: 내보내기 폴더 밖에 있음")
        elif not re.fullmatch(r"[A-Za-z0-9_\-./]+", rel):
            probs.append(f"{rel}: 이름에 영문·숫자·-·_ 아닌 글자")
        info = media_info(p_)
        tb = int(f.findtext("rate/timebase") or 0)
        if f.find("media/video") is not None:
            if not info.get("fps") or abs(info["fps"] - tb) > 0.05 and abs(info["fps"] - tb * 1000 / 1001) > 0.01:
                probs.append(f"{nm}: 영상 {info.get('fps')}fps인데 XML은 {tb}fps")
        a = f.find("media/audio")
        if a is not None:
            want_r = int(a.findtext("samplecharacteristics/samplerate") or 0)
            want_c = int(a.findtext("channelcount") or 0)
            if info.get("rate") != want_r or info.get("ch") != want_c:
                probs.append(f"{nm}: 실제 {info.get('rate')}Hz·{info.get('ch')}채널인데 XML은 {want_r}Hz·{want_c}채널")
            if not nm.lower().endswith(".wav"):
                probs.append(f"{nm}: 소리가 WAV가 아님")
    seqs = [int(x.findtext("rate/timebase") or 0) for x in tree.iter("sequence")]
    vf = [x for x in tree.iter("file") if x.find("media/video") is not None]
    if vf and seqs and any(t != int(vf[0].findtext("rate/timebase") or 0) for t in seqs):
        probs.append(f"시퀀스 fps {sorted(set(seqs))}가 영상 원본과 다름")
    return probs


def verify_package(d):
    """내려받는 묶음 전체 확인: 이름은 영문·숫자·-·_(확장자 앞), 소리 파일은 WAV 48kHz 스테레오, 영상은 원본(source/video)과 같은 fps, XML 대조."""
    probs = []
    vids = [os.path.join(r, f) for r, _, fs in os.walk(os.path.join(d, "source", "video")) for f in fs]
    want = (media_info(vids[0]).get("fps") if vids else None)
    for r, _, fs in os.walk(d):
        for f in fs:
            p_ = os.path.join(r, f)
            rel = os.path.relpath(p_, d).replace("\\", "/")
            if not all(re.fullmatch(r"[A-Za-z0-9_\-]+", x) for x in os.path.splitext(rel)[0].split("/")) or not re.fullmatch(r"(\.[A-Za-z0-9]+)?", os.path.splitext(rel)[1]):
                probs.append(f"{rel}: 이름에 영문·숫자·-·_ 아닌 글자")
            ext = os.path.splitext(f)[1].lower()
            if ext in (".mp3", ".m4a", ".aac", ".flac", ".ogg"):
                probs.append(f"{rel}: 소리가 WAV가 아님")
            elif ext == ".wav":
                i_ = media_info(p_)
                if i_.get("rate") != 48000 or i_.get("ch") != 2:
                    probs.append(f"{rel}: {i_.get('rate')}Hz·{i_.get('ch')}채널(48kHz 스테레오 아님)")
            elif ext == ".mp4" and want:
                i_ = media_info(p_)
                if i_.get("fps") and abs(i_["fps"] - want) > 0.05:
                    probs.append(f"{rel}: {i_['fps']}fps(원본 {want}fps와 다름)")
            elif ext == ".xml":
                probs += verify_edit_xml(p_, d)
    return probs


def edit_xml(path, name, clips, srcs, musics, vos, W, H, total, root, iso):
    """편집 프로젝트 XML(FCP7 xmeml — 프리미어 프로·다빈치). 12/16 대표 지시: 소스를 종류별·씬별로 나눈다.
    빈(폴더): 영상/대사/효과음(씬별) · 음악 · 내레이션. 시퀀스: 전체 + 씬마다 하나.
    줄: V1 영상 · A1·A2 대사 · A3·A4 효과음·현장음 · A5·A6 배경음악 · A7·A8 내레이션.
    12/22 대표 규칙(다음 화·수정본도 그대로): 파일은 root/source/{video,dialogue,sfx,music,narration}/S01…/ 에, 이름은 영문·숫자·-·_ 만.
    소리는 모두 WAV 48kHz 스테레오. XML·시퀀스 fps = 영상 원본 fps(지금 24)."""
    import urllib.parse
    from xml.sax.saxutils import escape as x
    src_fps = next((media_info(s_).get("fps") for s_ in srcs[:3] if media_info(s_).get("fps")), 24.0)
    fps = int(round(src_fps))
    ntsc = abs(src_fps - fps) > 0.01   # 23.976처럼
    fr = lambda s_: int(round(float(s_) * fps))
    rate = f"<rate><timebase>{fps}</timebase><ntsc>{'TRUE' if ntsc else 'FALSE'}</ntsc></rate>"
    to_wav = lambda a, b: ff("-i", a, "-vn", "-ac", "2", "-ar", "48000", "-c:a", "pcm_s16le", b)
    def url(p_):
        p_ = os.path.abspath(p_).replace("\\", "/")
        if not p_.startswith("/"):
            p_ = "/" + p_
        return "file://localhost" + urllib.parse.quote(p_, safe="/:")
    files, defined = {}, set()
    def fdef(fid):
        nm, p_, durf, video = files[fid]
        if fid in defined:
            return f'<file id="{fid}"/>'
        defined.add(fid)
        vid = f"<video><samplecharacteristics><width>{W}</width><height>{H}</height></samplecharacteristics></video>" if video else ""
        aud = "" if video else "<audio><samplecharacteristics><depth>16</depth><samplerate>48000</samplerate></samplecharacteristics><channelcount>2</channelcount></audio>"
        return f'<file id="{fid}"><name>{x(os.path.basename(p_))}</name><pathurl>{url(p_)}</pathurl>{rate}<duration>{durf}</duration><media>{vid}{aud}</media></file>'
    def place(kind, scene, nm, src_path, video, convert=None):
        nm = xml_safe(nm)
        d_ = os.path.join(root, "source", kind, scene) if scene else os.path.join(root, "source", kind)
        os.makedirs(d_, exist_ok=True)
        dst = os.path.join(d_, nm)
        if not os.path.exists(dst):
            if convert:
                convert(src_path, dst)
            else:
                shutil.copyfile(src_path, dst)
        fid = f"f{len(files) + 1}"
        files[fid] = (nm, dst, fr(media_secs(dst) or 1), video)
        return fid
    scene_of = lambda c: (lambda m: f"S{int(m.group(1)):02d}" if m else "S00")(re.search(r"S(\d+)", c.get("code") or ""))
    per_src = {}
    items = []   # 컷마다: 장면·위치·파일들
    for i, (c, src) in enumerate(zip(clips, srcs), 1):
        sc, code = scene_of(c), (c.get("code") or f"clip{i}").replace("/", "_")
        k = os.path.abspath(src)
        if k not in per_src:
            vf = place("video", sc, f"{code}.mp4", src, True, lambda a, b: ff("-i", a, "-an", "-c:v", "copy", b))
            sp = iso.get(k)
            if sp:
                af = place("dialogue", sc, f"{code}_dialogue.wav", sp[0], False, to_wav)
                sf = place("sfx", sc, f"{code}_sfx.wav", sp[1], False, to_wav)
            elif has_audio(src):
                af = place("dialogue", sc, f"{code}_dialogue_with_sfx.wav", src, False, to_wav)
                sf = None
            else:
                af = sf = None
            per_src[k] = (vf, af, sf)
        vf, af, sf = per_src[k]
        items.append({"i": i, "c": c, "scene": sc, "code": code, "v": vf, "a": af, "s": sf})
    mus = [(j, m, place("music", "", f"music_{j:02d}.wav", loc, False, to_wav)) for j, (m, loc) in enumerate(musics, 1)]
    nar = [(j, v, place("narration", "", f"narration_{j:02d}.wav", loc, False, to_wav)) for j, (v, loc) in enumerate(vos or [], 1)]
    def lvl(g):
        return ("" if abs(g - 1) < 0.01 else
                f'<filter><effect><name>Audio Levels</name><effectid>audiolevels</effectid><effecttype>audiolevels</effecttype><mediatype>audio</mediatype>'
                f'<parameter><parameterid>level</parameterid><name>Level</name><value>{g:.3f}</value></parameter></effect></filter>')
    uid = [0]
    def ci(nm, fid, st, en, cin, cout, trk=None, g=1.0):
        uid[0] += 1
        src_t = f"<sourcetrack><mediatype>audio</mediatype><trackindex>{trk}</trackindex></sourcetrack>" if trk else ""
        return (f'<clipitem id="ci{uid[0]}"><name>{x(nm)}</name><duration>{files[fid][2]}</duration>{rate}'
                f"<start>{st}</start><end>{en}</end><in>{cin}</in><out>{cout}</out>{fdef(fid)}{src_t}{lvl(g) if trk else ''}</clipitem>")
    def sequence(sid, title, sel, t0, t1):
        V, A = [], [[] for _ in range(8)]
        for it in sel:
            c = it["c"]
            st, en = fr(c["start"] - t0), fr(c["start"] - t0 + c["dur"])
            cin, cout = fr(c["in"]), fr(c["out"])
            V.append(ci(it["code"], it["v"], st, en, cin, cout))
            off = fr(float(c.get("voice_offset") or 0))
            ast = max(0, st + off)
            g = float(c.get("voice_gain") if c.get("voice_gain") is not None else 1)
            for idx, fid, lab in ((0, it["a"], "대사"), (2, it["s"], "효과음")):
                if fid:
                    for t in (1, 2):
                        A[idx + t - 1].append(ci(f"{it['code']} {lab}", fid, ast, ast + (en - st), cin, cout, t, g))
        for idx, lst, lab in ((4, mus, "음악"), (6, nar, "내레이션")):
            for j, m, fid in lst:
                s0 = float(m.get("start") or 0)
                if lab == "음악":
                    mi, mo = float(m.get("in") or 0), float(m.get("out") or 0) or (files[fid][2] / fps)
                    g = float(m.get("gain") if m.get("gain") is not None else 0.6)
                else:
                    mi, mo, g = 0.0, files[fid][2] / fps, float(m.get("gain") if m.get("gain") is not None else 1)
                e0 = s0 + (mo - mi)
                a_, b_ = max(s0, t0), min(e0, t1)
                if b_ - a_ < 0.05:
                    continue
                for t in (1, 2):
                    A[idx + t - 1].append(ci(m.get("name") or f"{lab} {j}", fid, fr(a_ - t0), fr(b_ - t0), fr(mi + a_ - s0), fr(mi + b_ - s0), t, g))
        trk = lambda its: "<track>" + "".join(its) + "</track>"
        return (f'<sequence id="{sid}"><name>{x(title)}</name><duration>{fr(t1 - t0)}</duration>{rate}'
                f"<media><video><format><samplecharacteristics><width>{W}</width><height>{H}</height><pixelaspectratio>square</pixelaspectratio>{rate}</samplecharacteristics></format>"
                f"{trk(V)}</video><audio>{''.join(trk(a) for a in A if a)}</audio></media></sequence>")
    def mclip(fid):
        nm, p_, durf, video = files[fid]
        kind = "video" if video else "audio"
        return (f'<clip id="m{fid}"><name>{x(os.path.splitext(nm)[0])}</name><duration>{durf}</duration>{rate}'
                f"<media><{kind}><track><clipitem id=\"mi{fid}\"><name>{x(nm)}</name><duration>{durf}</duration>{rate}<start>0</start><end>{durf}</end>"
                f"<in>0</in><out>{durf}</out>{fdef(fid)}</clipitem></track></{kind}></media></clip>")
    def bin_(nm, inner):
        return f"<bin><name>{x(nm)}</name><children>{''.join(inner)}</children></bin>"
    scenes = sorted({it["scene"] for it in items})
    bins = []
    for kind, key in (("영상", "v"), ("대사", "a"), ("효과음·현장음", "s")):
        sub = [bin_(sc, [mclip(f) for f in dict.fromkeys(it[key] for it in items if it["scene"] == sc and it[key])]) for sc in scenes]
        sub = [b for b, sc in zip(sub, scenes) if any(it[key] for it in items if it["scene"] == sc)]
        if sub:
            bins.append(bin_(kind, sub))
    if mus:
        bins.append(bin_("음악", [mclip(fid) for _, _, fid in mus]))
    if nar:
        bins.append(bin_("내레이션", [mclip(fid) for _, _, fid in nar]))
    seqs = [sequence("seq_all", f"{name} 전체", items, 0.0, total)]
    for sc in scenes:
        sel = [it for it in items if it["scene"] == sc]
        t0 = min(it["c"]["start"] for it in sel)
        t1 = max(it["c"]["start"] + it["c"]["dur"] for it in sel)
        seqs.append(sequence(f"seq_{sc}", f"{name} {sc}", sel, t0, t1))
    xml = (f'<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE xmeml>\n<xmeml version="4"><project><name>{x(name)}</name><children>'
           + "".join(bins) + bin_("시퀀스", seqs) + "</children></project></xmeml>")
    with open(path, "w", encoding="utf-8") as f:
        f.write(xml)
    return {"scenes": len(scenes), "files": len(files), "sfx": any(it["s"] for it in items), "fps": fps}


def diarized_swap(voice_wav, lines, speakers, secs, work, out_wav, cut, ep):
    """여러 명이 말하는 컷: 받아쓰기로 화자별 말한 구간을 찾고, 구간마다 그 인물 목소리로 바꿔 같은 시간에 다시 놓는다.
    말하지 않는 구간의 현장음은 원래 소리 그대로. 화자 연결은 대본의 첫 등장 순서 = 받아쓰기의 첫 등장 순서."""
    try:
        progress(f"{cut['code']} 여러 명 대사: 화자별 구간을 찾는 중")
        segs = stt_speakers(voice_wav)
    except Exception as ex:
        log(f"화자 구분 실패(이어 붙이기로): {ex}")
        return 0
    order_script = list(dict.fromkeys(ln.get("speaker") for ln in lines if ln.get("speaker")))
    order_heard = list(dict.fromkeys(s["speaker"] for s in segs))
    if not segs or len(order_heard) > len(order_script) + 1:
        return 0
    m = {h: order_script[i] for i, h in enumerate(order_heard) if i < len(order_script)}
    pieces = []
    for k, sg in enumerate(segs):
        who = m.get(sg["speaker"])
        vid = speakers.get(who)
        if not vid:
            continue
        a, b = max(0.0, sg["s"] - 0.05), min(secs, sg["e"] + 0.12)
        src = os.path.join(work, f"seg{k}.wav")
        ff("-i", voice_wav, "-ss", f"{a:.2f}", "-to", f"{b:.2f}", "-ac", "1", "-ar", "44100", src)
        conv = os.path.join(work, f"seg{k}.mp3")
        with open(conv, "wb") as f:
            f.write(el_sts(src, vid))
        pieces.append((conv, a, b))
    if not pieces:
        return 0
    mute = ",".join(f"volume=enable='between(t,{a:.2f},{b:.2f})':volume=0" for _, a, b in pieces)
    inputs, filt = ["-i", voice_wav], [f"[0:a]{mute},aformat=channel_layouts=stereo[bg]"]
    for k, (p, a, b) in enumerate(pieces, 1):
        inputs += ["-i", p]
        filt.append(f"[{k}:a]atrim=0:{b - a + 0.05:.2f},adelay={int(a * 1000)}|{int(a * 1000)},aformat=channel_layouts=stereo[v{k}]")
    mix = "[bg]" + "".join(f"[v{k}]" for k in range(1, len(pieces) + 1)) + f"amix=inputs={len(pieces) + 1}:normalize=0,apad,atrim=0:{secs}[out]"
    ff(*inputs, "-filter_complex", ";".join(filt) + ";" + mix, "-map", "[out]", "-ar", "48000", "-c:a", "pcm_s16le", out_wav)
    log_cost("audio", "elevenlabs", "speech-to-speech", {"seconds": round(sum(b - a for _, a, b in pieces), 1)}, episode_id=ep,
             scene_no=cut.get("scene_no"), cut_id=cut.get("code"), outcome="success", note="화자별 목소리 바꾸기")
    return len(pieces)


def apply_dialogue_tool(ctx, gen, cut, files, tmp, ep):
    """설정 '대사 도구'가 ElevenLabs면 영상의 대사를 바이블 인물 목소리로 바꿔 입힌다.
    - 영상에 소리가 있고 화자가 한 명: 목소리 바꾸기(타이밍·감정 유지, 음색만 교체)
    - 영상에 소리가 없거나(예: Kling) 화자가 여럿: 대사 미리 듣기(TTS)를 순서대로 이어 붙인다(입 모양과 어긋날 수 있음)
    원래 영상 소리는 씬 폴더에 '_원음.wav'로 남기고, 대사 줄과 미리보기·감수용 영상은 바꾼 소리로 만든다."""
    if (gen.get("dialogue_tool") or "higgsfield") != "elevenlabs":
        return tmp
    lines = [ln for ln in (cut.get("voice_lines") or parse_dialogue(cut.get("dialogue"))) if (ln.get("text") or "").strip()]
    if not lines:
        return tmp
    speakers = {}
    for ln in lines:
        vid, _ = voice_for(ctx, ln.get("speaker") or "")
        if vid:
            speakers[ln.get("speaker")] = vid
    if not speakers:
        log(f"{cut['code']} 바이블에 목소리가 정해진 인물이 없어 영상 소리 그대로 둡니다")
        return tmp
    secs = float(cut.get("seconds") or 6)
    work = os.path.join(HOME, "work", f"dlg_{uuid.uuid4().hex[:6]}")
    os.makedirs(work, exist_ok=True)
    out_wav = os.path.join(work, "voice.wav")
    try:
        if files.get("voice") and len(speakers) == 1 and len({ln.get("speaker") for ln in lines}) == 1:
            progress(f"{cut['code']} 대사를 바이블 목소리로 바꾸는 중(ElevenLabs 목소리 바꾸기)")
            mp3 = os.path.join(work, "sts.mp3")
            with open(mp3, "wb") as f:
                f.write(el_sts(files["voice"], list(speakers.values())[0]))
            ff("-i", mp3, "-ac", "2", "-ar", "48000", "-af", f"apad,atrim=0:{secs}", "-c:a", "pcm_s16le", out_wav)
            how = "목소리 바꾸기"
            log_cost("audio", "elevenlabs", "speech-to-speech", {"seconds": secs}, episode_id=ep, scene_no=cut.get("scene_no"), cut_id=cut.get("code"),
                     outcome="success", note="대사 목소리 바꾸기")
        elif files.get("voice") and (segs := diarized_swap(files["voice"], lines, speakers, secs, work, out_wav, cut, ep)):
            how = f"화자별 목소리 바꾸기 {segs}구간"
        else:
            progress(f"{cut['code']} 대사를 바이블 목소리로 읽혀 이어 붙이는 중(ElevenLabs)")
            parts, t0 = [], 0.3
            for i, ln in enumerate(lines):
                vid = speakers.get(ln.get("speaker"))
                if not vid:
                    continue
                p = os.path.join(work, f"l{i}.mp3")
                got = False
                if ln.get("path"):
                    try:
                        fetch_to(storage_signed_url("takes", ln["path"], 3600), p)
                        got = True
                    except Exception:
                        got = False
                if not got:
                    with open(p, "wb") as f:
                        f.write(tts_line(vid, ln["text"], ln.get("tags") or "", gen.get("tts_model") or "eleven_v3"))
                parts.append((p, t0))
                t0 += max(0.6, len(audio_curve(p)) * 0.25) + 0.25
            if not parts:
                return tmp
            inputs, filt = [], []
            for k, (p, st) in enumerate(parts):
                inputs += ["-i", p]
                filt.append(f"[{k}:a]adelay={int(st * 1000)}|{int(st * 1000)},aformat=channel_layouts=stereo[a{k}]")
            mix = "".join(f"[a{k}]" for k in range(len(parts))) + f"amix=inputs={len(parts)}:normalize=0,apad,atrim=0:{secs}[out]"
            ff(*inputs, "-filter_complex", ";".join(filt) + ";" + mix, "-map", "[out]", "-ar", "48000", "-c:a", "pcm_s16le", out_wav)
            how = "대사 읽기 이어 붙이기"
        if files.get("voice"):
            keep = files["voice"].replace(".wav", "_원음.wav")
            shutil.copyfile(files["voice"], keep)
            shutil.copyfile(out_wav, files["voice"])
        else:
            dst = os.path.join(files["folder"], SUB["voice"], os.path.basename(files["video"]).replace(".mp4", ".wav"))
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copyfile(out_wav, dst)
            files["voice"] = dst
        mixed = tmp.replace(".mp4", "_el.mp4")
        ff("-i", files["video"], "-i", out_wav, "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-c:a", "aac", "-shortest", mixed)
        files["dialogue_tool"] = f"ElevenLabs({how})"
        log(f"{cut['code']} 대사 ElevenLabs로 교체: {how}")
        return mixed
    except Exception as ex:
        log(f"{cut['code']} 대사 바꾸기 실패(영상 소리 그대로): {ex}")
        return tmp
    finally:
        shutil.rmtree(work, ignore_errors=True)


def stt_speakers(path, model="scribe_v1"):
    """받아쓰기 + 화자 구분: [{speaker, s, e, text}] 말한 구간 목록(같은 화자 연속 단어는 한 구간)."""
    boundary = "----nyx" + uuid.uuid4().hex
    with open(path, "rb") as f:
        data = f.read()
    def part(name, value):
        return f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
    body = part("model_id", model) + part("language_code", "kor") + part("diarize", "true") + part("timestamps_granularity", "word") + \
        (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="a.wav"\r\nContent-Type: audio/wav\r\n\r\n').encode() + data + f"\r\n--{boundary}--\r\n".encode()
    req = urllib.request.Request("https://api.elevenlabs.io/v1/speech-to-text", data=body, method="POST",
                                 headers={"xi-api-key": el_key(), "Content-Type": f"multipart/form-data; boundary={boundary}"})
    try:
        with urllib.request.urlopen(req, timeout=300) as r:
            d = json.loads(r.read())
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"화자 구분 받아쓰기 실패 {e.code}: {e.read()[:160]!r}") from None
    segs = []
    for w in d.get("words") or []:
        if w.get("type", "word") != "word":
            continue
        spk, s, e = w.get("speaker_id") or "speaker_0", float(w.get("start") or 0), float(w.get("end") or 0)
        if segs and segs[-1]["speaker"] == spk and s - segs[-1]["e"] < 0.8:
            segs[-1]["e"] = e
            segs[-1]["text"] += " " + (w.get("text") or "")
        else:
            segs.append({"speaker": spk, "s": s, "e": e, "text": w.get("text") or ""})
    return segs


def stt_words(path, model="scribe_v1"):
    """ElevenLabs 받아쓰기: 단어와 시간. 영상 소리 감수에 쓴다."""
    key = el_key()
    boundary = "----nyx" + uuid.uuid4().hex
    with open(path, "rb") as f:
        data = f.read()
    def part(name, value):
        return f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
    last = None
    for mdl in (model, "scribe_v2", "scribe_v1"):
        body = part("model_id", mdl) + part("language_code", "kor") + part("timestamps_granularity", "word") + \
            (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="a.wav"\r\nContent-Type: audio/wav\r\n\r\n').encode() + data + f"\r\n--{boundary}--\r\n".encode()
        req = urllib.request.Request("https://api.elevenlabs.io/v1/speech-to-text", data=body, method="POST",
                                     headers={"xi-api-key": key, "Content-Type": f"multipart/form-data; boundary={boundary}"})
        try:
            with urllib.request.urlopen(req, timeout=300) as r:
                d = json.loads(r.read())
            words = [{"w": w.get("text"), "s": round(w.get("start") or 0, 2), "e": round(w.get("end") or 0, 2)}
                     for w in d.get("words") or [] if w.get("type", "word") == "word"]
            return d.get("text") or "", words
        except urllib.error.HTTPError as e:
            last = f"{e.code}: {e.read()[:160]!r}"
            if e.code not in (400, 404, 422):
                break
    raise RuntimeError(f"받아쓰기 실패 {last}")


GROK_IMAGE = "xai/grok-imagine-image-2.0"
# 영상 모델(Higgsfield 안에서 고름). 경로·입력값은 Higgsfield 공개 문서 기준(2026-11)
VIDEO_MODELS = {
    "seedance-2.5": {"key": "seedance-2.5", "name": "Seedance 2.5", "base": "bytedance/seedance-2.5", "audio": True, "ms": True, "voices": True, "max": 30,
                     "res": ["480p", "720p", "1080p"], "routes": {"i2v": "image-to-video", "ref": "reference-to-video", "t2v": "text-to-video"}},
    # 12/16 힉스필드 API로 확인: kling-video/v4.0/reference-to-video(최대 30초, image_urls와 elements 칸 — 사진을 주면 elements는 빈 목록)
    "kling-4.0": {"key": "kling-4.0", "name": "Kling 4.0", "base": "kling-video/v4.0", "audio": True, "ms": True, "voices": False, "max": 30, "tag": "@",
                  "res": ["720p", "1080p"], "routes": {"i2v": "image-to-video", "ref": "reference-to-video", "t2v": "text-to-video"}},
    # 12/16 확인: alibaba/happy-wan/reference-to-video(최대 45초, Seedance와 같은 image_urls·audio_urls 칸)
    "happy-wan": {"key": "happy-wan", "name": "Happy Wan", "base": "alibaba/happy-wan", "audio": True, "ms": True, "voices": True, "max": 45,
                  "res": ["480p", "720p", "1080p"], "routes": {"ref": "reference-to-video", "t2v": "text-to-video"}},
}


def ms_model(gen):
    """새 방식(멀티샷)에 쓸 영상 모델: 설정에서 고른 것(멀티샷을 지원하는 것만), 아니면 Seedance 2.5."""
    vm = VIDEO_MODELS.get((gen or {}).get("video_model") or "seedance-2.5")
    return vm if vm and vm.get("ms") else VIDEO_MODELS["seedance-2.5"]


def ms_adapt(vm, body):
    """Seedance 기준으로 만든 멀티샷 요청을 고른 모델의 입력 형식에 맞춘다."""
    b = dict(body)
    b["duration"] = max(3, min(vm.get("max", 30), int(b.get("duration") or 8)))
    if b.get("resolution") not in vm["res"]:
        b["resolution"] = vm["res"][0]
    if not vm.get("voices"):   # 승인 목소리(참고 소리)를 못 받는 모델: Audio 줄을 빼고 모델이 목소리를 만든다
        b.pop("audio_urls", None)
        b["prompt"] = "\n".join(ln for ln in (b.get("prompt") or "").split("\n") if not re.match(r"\s*Audio \d+ =", ln))
        b["prompt"] = re.sub(r"(?:\s*Every \S+ line must use exactly this voice[^.]*\.)", "", b["prompt"])
    if vm.get("tag") == "@":   # Kling은 참고 사진을 @Image1처럼 부른다
        b["prompt"] = re.sub(r"\bImage (\d+)\b", r"@Image\1", b.get("prompt") or "")
    if vm["key"] == "kling-4.0" and b.get("image_urls"):
        b["elements"] = []
    return b
SOUL2 = "higgsfield-ai/soul/v2/standard"
# 사진 모델 (Higgsfield 공개 API 기준, 2026-11 내 키로 확인)
# - Seedream 5.0 Pro: 기본. 참고 사진이 있으면 /edit(image_urls 1~10장), 없으면 /text-to-image
# - Nano Banana Pro: 주소(nano-banana-pro, nano-banana-pro/edit)는 있으나 2026-11 현재 "model_disabled"(꺼져 있음).
#   'auto'·'nano'는 켜져 있으면 나노바나나 프로, 꺼져 있으면 Seedream 5.0 Pro로 만든다(예전처럼 몰래 Grok으로 바꾸지 않음).
SEEDREAM5 = "bytedance/seedream/v5.0/pro"
KLING_IMG4 = "kling-image/v4.0"
NANO_PRO = "nano-banana-pro"
IMAGE_ROUTES = {SEEDREAM5: ("/edit", "/text-to-image"), KLING_IMG4: ("/edit", "/text-to-image"), NANO_PRO: ("/edit", "")}
IMAGE_EXTRA = {SEEDREAM5: {"resolution": "2k"}, KLING_IMG4: {"resolution": "2k"}}
IMAGE_ALIAS = {"seedream": SEEDREAM5, "kling": KLING_IMG4, "grok": GROK_IMAGE}
MODEL_LABEL = {SEEDREAM5: "Seedream 5.0 Pro", KLING_IMG4: "Kling Image 4.0", NANO_PRO: "나노바나나 프로", GROK_IMAGE: "Grok Imagine 2.0", SOUL2: "Soul 2"}


def model_label(m):
    base = image_base(m)
    return MODEL_LABEL.get(base, m)


def image_base(m):
    m = (m or "").strip().strip("/")
    for base in IMAGE_ROUTES:
        if m == base or m.startswith(base + "/"):
            return base
    return m


def image_route(m, has_refs):
    """모델 이름 → 실제 요청 주소(참고 사진이 있으면 편집·참고용 주소)."""
    m = (m or "").strip().strip("/")
    if m in IMAGE_ROUTES:
        return m + IMAGE_ROUTES[m][0 if has_refs else 1]
    return m


def hf_probe(path):
    code, data = http_json(f"https://api.higgsfield.ai/{path}", {**hf_auth_headers(), "Content-Type": "application/json",
                           "Accept": "application/json"}, "POST", {}, timeout=30)
    return code, data


NANO_STATE = {"ok": None, "why": "", "at": 0.0}


def nano_available():
    """나노바나나 프로가 지금 켜져 있나(빈 요청으로 확인, 생성·비용 없음). 켜짐은 6시간, 꺼짐은 30분 기억."""
    if NANO_STATE["ok"] is not None and time.time() - NANO_STATE["at"] < (21600 if NANO_STATE["ok"] else 1800):
        return NANO_STATE["ok"]
    try:
        code, data = hf_probe(NANO_PRO + "/edit")
    except Exception as ex:
        code, data = 0, {"detail": str(ex)[:120]}
    ok = code in (400, 422)
    why = "" if ok else ((data or {}).get("detail") if isinstance(data, dict) else "") or f"응답 {code}"
    NANO_STATE.update(ok=ok, why=str(why)[:120], at=time.time())
    log(f"나노바나나 프로 확인: {code} {'' if ok else why}")
    return ok


def resolve_image_model(gen):
    """사진 모델 이름. 설정에 경로가 있으면 그대로, 'seedream'·'kling'·'grok'은 그 모델,
    'auto'·'nano'·비어 있으면 나노바나나 프로(켜져 있을 때) → 아니면 Seedream 5.0 Pro."""
    want = (gen.get("image_model") or "auto").strip().strip("/")
    if want in IMAGE_ALIAS:
        return IMAGE_ALIAS[want]
    if want not in ("auto", "nano", "") and want != NANO_PRO:
        return want
    if nano_available():
        return NANO_PRO
    log(f"나노바나나 프로를 지금 Higgsfield API에서 쓸 수 없어({NANO_STATE['why']}) Seedream 5.0 Pro로 만듭니다")
    return SEEDREAM5


def char_photo_model(cm):
    """인물 사진(후보·기준 사진) 설정값 → 사진 모델 이름. soul2는 따로 처리."""
    return resolve_image_model({"image_model": cm or "seedream"})


def find_image_urls(d, out=None):
    out = [] if out is None else out
    if isinstance(d, dict):
        if isinstance(d.get("url"), str) and d["url"].startswith("http"):
            out.append(d["url"])
        for v in d.values():
            find_image_urls(v, out)
    elif isinstance(d, list):
        for x in d:
            find_image_urls(x, out)
    elif isinstance(d, str) and d.startswith("http") and re.search(r"\.(png|jpe?g|webp)(\?|$)", d, re.I):
        out.append(d)
    return list(dict.fromkeys(out))


def hf_submit_wait(path, body, what="사진", timeout=900):
    """Higgsfield에 요청을 넣고 끝날 때까지 기다려 완료 응답을 돌려준다."""
    hdr = {**hf_auth_headers(), "Content-Type": "application/json", "Accept": "application/json"}
    body = {**IMAGE_EXTRA.get(image_base(path), {}), **body}
    path = image_route(path, bool(body.get("image_urls")))
    code, data = http_json(f"https://api.higgsfield.ai/{path.strip('/')}", hdr, "POST", body, timeout=120)
    if code not in (200, 201, 202) or not isinstance(data, dict):
        raise RuntimeError(f"{what} 요청 실패 {code} ({model_label(path)}): {str(data)[:300]}")
    cid = hf_cost_start(image_base(path), {"images": int(body.get("batch_size") or 1)}, f"{what} ({model_label(path)})")
    if find_image_urls(data.get("images") or []) or data.get("status") == "completed":
        hf_cost_end(cid, True)
        return data
    rid = data.get("request_id") or data.get("id")
    status_url = data.get("status_url") or f"https://api.higgsfield.ai/requests/{rid}/status"
    deadline = time.time() + timeout
    while time.time() < deadline:
        time.sleep(4)
        try:
            _, st = http_json(status_url, {**hf_auth_headers(), "Accept": "application/json"}, timeout=60)
        except Exception:
            continue
        s = (st or {}).get("status") if isinstance(st, dict) else None
        if s in ("failed", "nsfw", "canceled"):
            hf_cost_end(cid, False, f"{what} 생성 {s}")
            raise RuntimeError(f"{what} 생성 {s}")
        if s == "completed":
            hf_cost_end(cid, True)
            return st
        el = int(time.time() - (deadline - timeout))
        progress(f"Higgsfield {what}: {'차례 기다리는 중(Higgsfield 대기열)' if s in ('queued', 'pending', None) else '만드는 중'} · {el // 60}분 {el % 60}초 지남")
    hf_cost_end(cid, False, f"{what} 생성 시간 초과")
    raise RuntimeError(f"{what} 생성 시간 초과")


def soul_images(prompt, n=4, aspect="3:4", soul_id=None, strength=0.9):
    """Soul 2: 실사 인물 사진. soul_id가 있으면 그 얼굴로."""
    body = {"prompt": prompt[:2000], "batch_size": 4 if n > 1 else 1, "resolution": "1080p", "aspect_ratio": aspect, "enhance_prompt": False}
    if soul_id:
        body.update({"custom_reference_id": soul_id, "custom_reference_strength": strength})
    st = hf_submit_wait(SOUL2, body, "인물 사진")
    urls = find_image_urls(st.get("images") or st)
    if not urls:
        raise RuntimeError(f"인물 사진 주소를 찾지 못함: {str(st)[:200]}")
    return urls[:n]


def soul_train(name, image_urls, timeout=3600):
    """Soul ID(이 인물 전용 얼굴 모델)를 학습시키고 id를 돌려준다."""
    hdr = {**hf_auth_headers(), "Content-Type": "application/json", "Accept": "application/json"}
    code, data = http_json("https://api.higgsfield.ai/v1/custom-references", hdr, "POST", {
        "name": name[:80], "model_version": "v2",
        "input_images": [{"type": "image_url", "image_url": u} for u in image_urls[:100]]}, timeout=120)
    if code not in (200, 201, 202) or not isinstance(data, dict) or not data.get("id"):
        raise RuntimeError(f"얼굴 학습 요청 실패 {code}: {str(data)[:300]}")
    sid = data["id"]
    cid = hf_cost_start("soul-id-training", {"calls": 1}, f"얼굴 학습: {name}")
    deadline = time.time() + timeout
    while time.time() < deadline:
        time.sleep(15)
        try:
            _, st = http_json(f"https://api.higgsfield.ai/v1/custom-references/{sid}", {**hf_auth_headers(), "Accept": "application/json"}, timeout=60)
        except Exception:
            continue
        s = (st or {}).get("status")
        if s == "completed":
            hf_cost_end(cid, True)
            return sid
        if s in ("failed", "canceled"):
            hf_cost_end(cid, False, f"얼굴 학습 {s}")
            raise RuntimeError(f"얼굴 학습 실패: {str(st)[:200]}")
        progress(f"얼굴 학습 중… ({s or '대기'})")
    hf_cost_end(cid, False, "얼굴 학습 시간 초과")
    raise RuntimeError("얼굴 학습 시간 초과")


def hf_image(prompt, refs, aspect, model_path):
    """Higgsfield 장면 사진(참고 사진으로 얼굴·의상·장소 고정)."""
    base = image_base(model_path or SEEDREAM5)
    model_path = image_route(base, bool(refs))
    body = {"prompt": prompt, "aspect_ratio": aspect, **IMAGE_EXTRA.get(base, {})}
    if refs:
        body["image_urls"] = refs[:8]
    code, data = http_json(f"https://api.higgsfield.ai/{model_path.strip('/')}",
                           {**hf_auth_headers(), "Content-Type": "application/json", "Accept": "application/json"}, "POST", body, timeout=120)
    if code in (400, 422) and refs:
        log(f"사진 모델이 image_urls를 받지 않음, input_images로 다시: {str(data)[:160]}")
        body.pop("image_urls")
        body["input_images"] = [{"type": "image_url", "image_url": u} for u in refs[:8]]
        code, data = http_json(f"https://api.higgsfield.ai/{model_path.strip('/')}",
                               {**hf_auth_headers(), "Content-Type": "application/json", "Accept": "application/json"}, "POST", body, timeout=120)
    if code not in (200, 201, 202) or not isinstance(data, dict):
        raise RuntimeError(f"사진 요청 실패 {code} ({model_label(model_path)}): {str(data)[:300]}")
    rid = data.get("request_id") or data.get("id")
    cid = hf_cost_start(base, {"images": 1}, f"장면 사진 ({model_label(base)})")
    url = find_image_url(data)
    status_url = data.get("status_url") or f"https://api.higgsfield.ai/requests/{rid}/status"
    deadline = time.time() + 600
    while not url and time.time() < deadline:
        time.sleep(4)
        try:
            _, st = http_json(status_url, {**hf_auth_headers(), "Accept": "application/json"}, timeout=60)
        except Exception:
            continue
        s = (st or {}).get("status") if isinstance(st, dict) else None
        if s in ("failed", "nsfw", "canceled"):
            why = next((str(st.get(k))[:160] for k in ("error", "message", "reason", "detail") if st.get(k)), "")
            hf_cost_end(cid, False, f"사진 생성 {s}" + (f": {why}" if why else ""))
            raise RuntimeError(f"사진 생성 {s}" + (f": {why}" if why else ""))
        if s == "completed":
            url = find_image_url(st)
            if not url:
                hf_cost_end(cid, False, "사진 주소를 받지 못함")
                raise RuntimeError(f"사진 주소를 찾지 못함: {str(st)[:200]}")
    if not url:
        hf_cost_end(cid, False, "사진 생성 시간 초과")
        raise RuntimeError("사진 생성 시간 초과")
    hf_cost_end(cid, True)
    return url


def find_image_url(d):
    if isinstance(d, dict):
        for k in ("images", "image", "output", "outputs", "result", "results", "data"):
            if k in d:
                u = find_image_url(d[k])
                if u:
                    return u
        if isinstance(d.get("url"), str) and d["url"].startswith("http"):
            return d["url"]
        for v in d.values():
            u = find_image_url(v)
            if u:
                return u
    elif isinstance(d, list):
        for x in d:
            u = find_image_url(x)
            if u:
                return u
    elif isinstance(d, str) and d.startswith("http") and re.search(r"\.(png|jpe?g|webp)(\?|$)", d, re.I):
        return d
    return None


PHOTO_CATS = ("character", "location", "background", "prop")


TEMP_REF_LOCKS, TEMP_REF_DONE = {}, {}
_TEMP_GUARD = threading.Lock()


def ensure_temp_refs(ctx, names, gen, ep=None):
    """컷에 나오는 바이블 항목에 사진이 하나도 없으면, 작가실 묘사로 사진 1장을 만들어 '임시 기준 사진'으로 고정한다.
    그래야 임의로 정해진 모습이라도 모든 컷에서 같게 나온다. 대표가 사진을 올리면 그쪽이 우선."""
    for n in dict.fromkeys(names or []):
        b = bible_entry(ctx, n)
        if not b or b.get("category") not in PHOTO_CATS or b.get("images") or b.get("temp_image") or not b.get("entry_id"):
            continue
        if b.get("essential") is False:   # 필수가 아닌 항목: 미리 만들지 않고, 처음 나온 장면 사진을 참고로 쓴다
            continue
        twin = bible_entry(ctx, b.get("same_as")) if b.get("same_as") else None
        if twin and (twin.get("images") or twin.get("temp_image")):
            continue
        with _TEMP_GUARD:
            lk = TEMP_REF_LOCKS.setdefault(b["entry_id"], threading.Lock())
        with lk:   # 같은 인물 임시 사진을 두 줄이 따로 사서 컷마다 얼굴이 달라지던 문제
            if TEMP_REF_DONE.get(b["entry_id"]):
                b["temp_image"] = TEMP_REF_DONE[b["entry_id"]]
                continue
            _make_temp_ref(b, n, gen, ep)


def _make_temp_ref(b, n, gen, ep):
    """임시 기준 사진 1장 만들기(잠금 안에서 부름)."""
    prompt = (b.get("prompt_en") or b.get("description") or n).strip()
    try:
        progress(f"'{n}' 사진이 비어 있어 작가실 묘사로 임시 기준 사진을 만드는 중")
        if b["category"] == "character":
            url, model = soul_images(prompt + " Neutral expression, plain light grey background. " + PHOTO_LOOK, n=1, aspect="3:4")[0], SOUL2
        else:
            model = resolve_image_model(gen)
            look = {"prop": " Photorealistic product photograph of the object alone, plain neutral background, no people, no text.",
                    "background": " Photorealistic wide background plate photograph, no people, no text."}.get(
                b["category"], " Photorealistic location photograph, natural light, no people, no text.")
            st = hf_submit_wait(model, {"prompt": prompt + look, "aspect_ratio": "9:16"}, "임시 사진")
            url = (find_image_urls(st.get("images") or st) or [None])[0]
            if not url:
                raise RuntimeError("사진 주소가 없습니다")
        path = upload_from_url(url, f"bible_temp/{b['entry_id']}/{uuid.uuid4().hex[:8]}.jpg")
        b["temp_image"] = rpc("agent_bible_set_temp_photo", p_token=TOKEN, p_entry=b["entry_id"], p_path=path, p_model=model) or {"path": path}
        TEMP_REF_DONE[b["entry_id"]] = b["temp_image"]
        log(f"'{n}' 임시 기준 사진 고정")
    except Exception as ex:
        log(f"'{n}' 임시 기준 사진 실패(묘사만으로 진행): {ex}")


# 대표 결정(11/27): 장소·배경 참고 사진은 무드만 가져가고, 그 사진의 구도·카메라 각도는 따르지 않는다(구도는 이 컷의 SHOT·FRAME)
PLACE_MOOD_NOTE = (" The location/background reference photos are for MOOD AND LOOK ONLY (materials, colors, lighting atmosphere, set dressing, sense of space):"
                   " do NOT copy their camera angle, framing, composition, lens or where people stand — follow the shot, angle and framing described in this prompt.")


def has_place_ref(ctx, names):
    """이 컷 참고 이름 중 장소·배경이 있나."""
    for n in names or []:
        b = bible_entry(ctx, n)
        if b and b.get("category") in ("location", "background"):
            return True
    return False


def bible_ref_urls(ctx, names, limit=4, per=1):
    return [u for _, u in bible_ref_pairs(ctx, names, limit, per)]


def bible_ref_pairs(ctx, names, limit=4, per=1):
    """(이름, 서명된 주소) 목록. 사진 없는 이름은 건너뛰되 이름표가 밀리지 않게 짝으로 돌려준다. 주소 만들기는 동시에."""
    bl = ctx.get("bible") or []
    imgs = {b["name"]: [("bible", p) for p in (b.get("images") or [])] for b in bl}
    for b in bl:   # 대표 사진이 없으면 쌓인 참고 사진(장면 사진) → 임시 기준 사진(자동) → 동일인의 사진
        if not imgs.get(b["name"]) and b.get("refs"):
            imgs[b["name"]] = [("takes", r["path"]) for r in b["refs"] if r.get("path")]
        if not imgs.get(b["name"]) and (b.get("temp_image") or {}).get("path"):
            imgs[b["name"]] = [("takes", b["temp_image"]["path"])]
    for b in bl:
        if not imgs.get(b["name"]) and b.get("same_as"):
            imgs[b["name"]] = imgs.get(b["same_as"]) or []
    want = []
    for n in names or []:
        if n not in imgs:
            b = bible_entry(ctx, n)
            n = b["name"] if b else n
        want += [(n, bucket, p) for bucket, p in imgs.get(n, [])[:per]]
    want = want[:limit + 2]   # 몇 장 실패해도 limit을 채울 만큼만 서명
    signed = parallel([(lambda b=b, p=p: storage_signed_url(b, p, 7200)) for _, b, p in want], workers=6)
    out = []
    for (n, _, _), u in zip(want, signed):
        if isinstance(u, Exception) or not u:
            log(f"참고 사진 주소 실패({n}): {u}")
        else:
            out.append((n, u))
    return out[:limit]


def bible_ref_blocks(ctx, names, limit=4):
    """감수용: 바이블 기준 사진을 Claude에게 보여 준다(작게)."""
    blocks = []
    for n, url in bible_ref_pairs(ctx, names, limit):
        try:
            tmp = os.path.join(HOME, "work", f"ref_{uuid.uuid4().hex[:6]}.img")
            fetch_to(url, tmp)
            small = tmp + ".jpg"
            ff("-i", tmp, "-vf", "scale=448:-2", "-q:v", "4", small)
            with open(small, "rb") as f:
                blocks += [{"type": "text", "text": f"[바이블 기준 사진: {n}]"},
                           {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": base64.b64encode(f.read()).decode()}}]
            for p in (tmp, small):
                os.remove(p)
        except Exception as ex:
            log(f"기준 사진 준비 실패({n}): {ex}")
    return blocks


def img_block(path, label):
    small = path + ".s.jpg"
    ff("-i", path, "-vf", "scale=448:-2", "-q:v", "4", small)
    with open(small, "rb") as f:
        b = [{"type": "text", "text": label}, {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": base64.b64encode(f.read()).decode()}}]
    os.remove(small)
    return b


PREP_KO = {"ready": "준비됨", "fix": "확인 필요", "failed": "실패"}


def photo_check(ctx, c, key, jpg, prev_end, gen, ep):
    """⑤ 장면 사진 점검(늘): 첫 장면 사진은 영상의 시작이라 사진이 틀리면 영상은 반드시 틀린다.
    인원수·팔다리·손에 든 것·자세·앞 쇼트와의 연결·바이블 얼굴을 본다."""
    p = c.get("prompt") or ""
    fr = c.get(key) or {}
    content = bible_ref_blocks(ctx, c.get("reference_names")) + img_block(jpg, f"[{'첫' if key == 'frame_first' else '끝'} 장면 사진 — 점검 대상]")
    content.append({"type": "text", "text": "[사진 지시]\n" + (fr.get("prompt") or "") + "\n\n[영상 프롬프트의 FRAME·HANDS·CHARACTERS·CONTINUITY]\n"
                    + "\n".join(f"{h}: {head_line(p, h)}" for h in ("FRAME", "HANDS", "CHARACTERS", "CONTINUITY") if head_line(p, h))
                    + f"\n\n[앞 쇼트 끝 상태]\n{prev_end or '(씬 첫 쇼트 또는 없음)'}"})
    system = (guide(ctx, "영상감수자") or "너는 영상감수자다.") + """

[지금 할 일: 영상의 첫 장면이 될 사진 점검 — 이 사진에서 영상이 시작된다]
1) 인원수: 사진 속 사람 수가 지시(FRAME)와 같은가. 같은 인물이 두 번 나오지 않는가(전경 흐린 어깨도 한 명).
2) 몸: 팔·손·손가락·다리 개수, 몸이 꼬이거나 합쳐진 곳이 없는가.
3) 손과 소품: 손에 든 것·소품의 위치가 지시와 같은가. 같은 소품이 두 개가 아닌가(펜 두 자루 등).
4) 자세·위치: 앉음/섬, 몸 방향, 화면 좌우 위치, 시선이 지시와 같은가.
5) 연결: 앞 쇼트 끝 상태(의상·소품 상태·빛)와 이어지는가.
6) 얼굴·의상이 바이블 참고 사진과 같은 사람·같은 옷인가. 화면 글자가 없는가.
작은 흠(배경 소품 모양·색감)은 pass. 위 1~4는 하나라도 틀리면 fix.
fix면 fix_prompt에 사진을 다시 만들 영어 프롬프트 전체를 준다(지시는 그대로 두고, 틀린 점을 막는 문장을 앞쪽에 분명히).
[답] <json>{"verdict": "pass|fix", "issues": ["한국어 한 줄씩"], "fix_prompt": "영어 전체(fix일 때만)"}</json>"""
    text, _ = claude(gen.get("claude_reviewer") or "claude-sonnet-5-5", system, content, max_tokens=2000, stage="keyframe_review",
                     episode_id=ep, scene_no=c.get("scene_no"), cut_code=c.get("code"), note="장면 사진 점검")
    d = safe_json(text) or {}
    return {"verdict": "fix" if d.get("verdict") == "fix" else "pass", "issues": [str(x)[:200] for x in (d.get("issues") or [])][:6],
            "fix_prompt": str(d.get("fix_prompt") or "")}


@task("prep_cut")
def t_prep_cut(t):
    """컷 설계 ②③: 승인 전 컷마다 대사 미리 듣기 + 장면 사진(첫·끝) + 영상감수자·감정감수자 사전 감수."""
    p = t.get("payload") or {}
    ep = t["episode_id"]
    cuts = [rpc("agent_get_cut", p_token=TOKEN, p_id=t["cut_id"])] if t.get("cut_id") else \
        rpc("agent_list_cuts", p_token=TOKEN, p_episode=ep, p_scene=t.get("scene_no"))
    retried = (t.get("attempts") or 1) > 1   # 끊긴 뒤 다시 집힌 일: 그때 '준비 중'에 멈춘 컷도 다시 한다
    # 생성 승인(approved)된 컷도 준비한다: 감독 보완 → 생성(재제작 승인·자동 재시도)에서 사진이 다시 만들어지지 않고 '준비할 컷 없음'으로 건너뛰던 문제
    cuts = [c for c in cuts if c and c.get("status") in ("designed", "failed", "hold", "approved")
            and (p.get("force") or c.get("prep_status") in ("none", "failed", "fix") or (retried and c.get("prep_status") == "preparing"))]
    if not cuts:
        return "준비할 컷이 없습니다"
    ctx = rpc("agent_context", p_token=TOKEN, p_episode=ep, p_version=cuts[0].get("script_version_id"))
    gen = (ctx.get("settings") or {}).get("generation") or {}
    sid = ((ctx.get("series") or {}).get("id")) or "series"
    enum = int((ctx.get("episode") or {}).get("number") or 0)

    def prep_one(c):
        code = c.get("code") or f"S{c['scene_no']}C{c['cut_no']}"
        if is_ms(c):   # 새 방식: 첫 프레임(장면 사진)을 만들지 않는다 — 참고 사진은 바이블 사진 그대로
            rpc("agent_update_cut", p_token=TOKEN, p_id=c["id"], p={"prep_status": "ready"})
            return f"{code}:ready"
        rpc("agent_update_cut", p_token=TOKEN, p_id=c["id"], p={"prep_status": "preparing"})
        base = f"{sid}/E{enum:02d}/S{int(c['scene_no']):02d}/prep/C{int(c['cut_no']):02d}_{uuid.uuid4().hex[:6]}"
        problems = []
        # ② 대사 미리 듣기 — 대표 결정(11/25): 목소리는 Seedance가 영상과 함께 만든다 → 미리 듣기(ElevenLabs)는 만들지 않는다
        lines = c.get("voice_lines") or parse_dialogue(c.get("dialogue"))
        if (gen.get("voice_source") or "seedance") == "seedance":
            lines = [{k: ln.get(k) for k in ("speaker", "text", "direction", "tags") if ln.get(k)} for ln in lines]
        for i, ln in (enumerate(lines) if (gen.get("voice_source") or "seedance") != "seedance" else []):
            if (gen.get("dialogue_tool") or "elevenlabs") == "none":   # 설정: 대사 도구 '쓰지 않음'
                ln["error"] = "설정에서 대사 도구를 '쓰지 않음'으로 해 두어 미리 듣기를 만들지 않았습니다"
                continue
            vid, vname = voice_for(ctx, ln.get("speaker") or "")
            ln.pop("voice_note", None)
            if not vid:   # 바이블에 목소리가 아직 없으면 → 추천 목소리로 먼저 들어 볼 수 있게(임시, 바이블 확정은 대표)
                try:
                    vid, vname = recommend_voice(ctx, ln.get("speaker") or "")
                except Exception as ex:
                    vid, vname = None, None
                    log(f"추천 목소리 찾기 실패: {ex}")
                if vid:
                    ln["voice_note"] = f"추천 목소리(임시): {vname} — 바이블 → 목소리에서 이 인물 목소리를 정하면 그 목소리로 바뀝니다"
            if not vid:
                ln["error"] = "바이블에 이 인물의 목소리가 없고, 추천 목소리도 찾지 못했습니다(ElevenLabs 키·연결 확인)"
                problems.append(f"{ln.get('speaker')} 목소리 없음")
                continue
            progress(f"{code} 대사 {i + 1}/{len(lines)} 미리 듣기 만드는 중 ({vname})")
            try:
                audio = tts_line(vid, ln["text"], ln.get("tags") or "", gen.get("tts_model") or "eleven_v3")
                local = os.path.join(HOME, "work", f"vl_{c['id']}_{i}.mp3")
                with open(local, "wb") as f:
                    f.write(audio)
                curve = audio_curve(local)
                ln["analysis"] = curve_summary(curve)
                ln["seconds"] = round(len(curve) * 0.25, 2)
                ln["path"] = storage_upload(f"{base}_v{i}.mp3", local, "audio/mpeg")
                ln.pop("error", None)
                os.remove(local)
                log_cost("audio", "elevenlabs", gen.get("tts_model") or "eleven_v3", {"characters": len(ln["text"])},
                         episode_id=ep, scene_no=c["scene_no"], cut_id=code, outcome="success", note="대사 미리 듣기")
            except Exception as ex:
                ln["error"] = str(ex)[:200]
                problems.append(f"대사 {i + 1} 실패")
        # ②' 쇼트 방식 내레이션(화면 밖 목소리): 영상에 넣지 않고 바이블 목소리로 따로 만들어 편집실 '내레이션' 줄에 깐다
        sh = shot_of(c)
        nar_changed = False
        # 대표 결정(12/1): 내레이션은 후반 작업 — 편집 탭 '내레이션 보관함'에서 대사·감정·목소리로 만들어 끌어 놓는다.
        # 감독의 shot.narration은 '이 순간 목소리가 들리고 인물이 반응한다'는 계획으로만 남기고 여기서는 목소리를 만들지 않는다.
        for i, nl in enumerate([] if gen.get("narration_in_prep") is not True else ((sh or {}).get("narration") or [])):
            if nl.get("path"):
                continue
            nar_changed = True
            try:
                vid, vname = voice_for(ctx, nl.get("speaker") or "")
                if not vid:
                    vid, vname = recommend_voice(ctx, nl.get("speaker") or "")
                if not vid:
                    raise RuntimeError("바이블에 이 인물 목소리가 없고 추천 목소리도 찾지 못했습니다(ElevenLabs 연결 확인)")
                progress(f"{code} 내레이션 {i + 1}/{len(sh['narration'])} 만드는 중 ({vname})")
                audio = tts_line(vid, nl["text"], nl.get("tags") or "", gen.get("tts_model") or "eleven_v3")
                local = os.path.join(HOME, "work", f"vo_{c['id']}_{i}.mp3")
                with open(local, "wb") as f:
                    f.write(audio)
                nl.update({"path": storage_upload(f"{base}_vo{i + 1}.mp3", local, "audio/mpeg"), "seconds": media_secs(local), "voice": vname, "error": None})
                os.remove(local)
                log_cost("audio", "elevenlabs", gen.get("tts_model") or "eleven_v3", {"characters": len(nl["text"])},
                         episode_id=ep, scene_no=c["scene_no"], cut_id=code, outcome="success", note="내레이션")
            except Exception as ex:
                nl["error"] = str(ex)[:200]
                problems.append(f"내레이션 {i + 1} 실패: {str(ex)[:120]}")
        # ③ 장면 사진 (첫 장면, 필요하면 끝 장면)
        frames = {}
        aspect = gen.get("aspect_ratio", "9:16")
        ensure_temp_refs(ctx, c.get("reference_names"), gen, ep)
        refs = bible_ref_urls(ctx, c.get("reference_names"), limit=8, per=3)
        imodel = resolve_image_model(gen)
        # 대표 결정(11/26): 첫 장면 사진은 필요한 컷만 — 앞 컷 마지막 장면에서 이어 시작하는 컷(씬 첫 컷 제외)은
        # 생성 때 앞 컷의 실제 마지막 장면을 첫 장면으로 쓰므로 만들지 않는다
        chained = bool(c.get("continue_prev")) and inum(c.get("cut_no")) > 1
        prev_end = ""
        try:   # 앞 쇼트 끝 상태(사진 점검용): 같은 씬 바로 앞 쇼트의 지시서 end_frame
            sc_cuts = rpc("agent_list_cuts", p_token=TOKEN, p_episode=ep, p_scene=c["scene_no"]) or []
            pv = max((x for x in sc_cuts if inum(x.get("cut_no")) < inum(c.get("cut_no")) and x.get("status") != "cancelled"),
                     key=lambda x: inum(x.get("cut_no")), default=None)
            if pv:
                prev_end = ((pv.get("shot_sheet") or {}).get("end_frame") or "") if isinstance(pv.get("shot_sheet"), dict) else ""
        except Exception as ex:
            log(f"앞 쇼트 끝 상태 읽기 실패(점검은 계속): {ex}")
        if chained:
            log(f"{code} 앞 컷에서 이어 시작 → 첫 장면 사진은 만들지 않음")
        for key, want in (("frame_first", not chained), ("frame_last", bool(c.get("use_end_frame")))):
            fr = dict(c.get(key) or {})
            if not want:
                continue
            fprompt = fr.get("prompt") or (c.get("prompt") or "")[:900] + (" — opening frame, still image." if key == "frame_first" else " — closing frame, still image.")
            progress(f"{code} {'첫' if key == 'frame_first' else '끝'} 장면 사진 만드는 중")
            try:
                fp = (fprompt + " Photorealistic live-action film still shot on a cinema camera, clean clear skin on every face, realistic flattering lighting."
                      " Keep each person's face, hair and outfit exactly as in the reference photos."
                      + (PLACE_MOOD_NOTE if has_place_ref(ctx, c.get("reference_names")) else "") + " No text, no subtitles.")
                url = None
                # 1화 시범(2026-11-29): 장면 사진이 4장에 1장꼴로 이유 없이 'failed' → 한 번 실패로 끝내지 않는다.
                # ① 같은 조건으로 한 번 더 ② 참고 사진을 3장으로 줄이고 프롬프트를 짧게 ③ (다른 모델이었으면) Seedream 5.0 Pro로
                tries = [(fp, refs, imodel), (fp, refs, imodel),
                         ((fprompt[:700] + " Photorealistic live-action film still. Keep each person's face, hair and outfit as in the reference photos. No text."), refs[:3], imodel)]
                if image_base(imodel) != SEEDREAM5:
                    tries.append((fp, refs, SEEDREAM5))
                last = None
                for i, (pp, rr, mm) in enumerate(tries):
                    try:
                        url = hf_image(pp, rr, aspect, mm)
                        imodel = mm
                        break
                    except Exception as ex1:
                        last = ex1
                        if re.search(r"잔액|credit|402|키가 없|401|403", str(ex1)):
                            raise
                        log(f"{code} 장면 사진 {i + 1}번째 시도 실패({str(ex1)[:120]}) → {'다시' if i + 1 < len(tries) else '포기'}")
                        time.sleep(3)
                if not url:
                    raise last
                local = os.path.join(HOME, "work", f"kf_{c['id']}_{key}.img")
                fetch_to(url, local)
                jpg = local + ".jpg"
                ff("-i", local, "-q:v", "2", jpg)
                fr.update({"prompt": fprompt, "path": storage_upload(f"{base}_{key}.jpg", jpg, "image/jpeg"), "status": "ready", "error": None})
                frames[key] = jpg
                os.remove(local)
                # ⑤ 사진 점검 → 틀리면 영상 전에 사진부터 다시(최대 2번)
                if gen.get("photo_check", True):
                    c[key] = fr
                    for k2 in range(3):
                        try:
                            pc = photo_check(ctx, c, key, jpg, prev_end, gen, ep)
                        except Exception as ex:
                            log(f"{code} 사진 점검 실패(사진은 그대로): {ex}")
                            break
                        fr["check"] = {**pc, "round": k2 + 1}
                        fr["check"].pop("fix_prompt", None)
                        if pc["verdict"] == "pass" or not pc.get("fix_prompt") or k2 == 2:
                            if pc["verdict"] == "fix":
                                problems.append("장면 사진 점검: " + "; ".join(pc["issues"][:2]))
                            break
                        progress(f"{code} 장면 사진 점검 지적({'; '.join(pc['issues'][:2])[:120]}) → 사진 다시 만드는 중({k2 + 1}/2)")
                        fprompt = pc["fix_prompt"]
                        fp2 = (fprompt + " Photorealistic live-action film still shot on a cinema camera, clean clear skin on every face, realistic flattering lighting."
                               " Keep each person's face, hair and outfit exactly as in the reference photos."
                               + (PLACE_MOOD_NOTE if has_place_ref(ctx, c.get("reference_names")) else "") + " No text, no subtitles.")
                        url = hf_image(fp2, refs, aspect, imodel)
                        fetch_to(url, local)
                        ff("-i", local, "-q:v", "2", jpg)
                        os.remove(local)
                        fr.update({"prompt": fprompt, "path": storage_upload(f"{base}_{key}_r{k2 + 1}.jpg", jpg, "image/jpeg")})
                        c[key] = fr
                if key == "frame_first":   # 필수가 아닌 장소·소품·배경: 이 장면 사진을 그 항목의 참고 사진으로 바이블에 쌓는다(최근 6장)
                    for n in dict.fromkeys(c.get("reference_names") or []):
                        b = bible_entry(ctx, n)
                        if b and b.get("essential") is False and b.get("category") in PHOTO_CATS and not b.get("images") and b.get("entry_id"):
                            try:
                                rpc("agent_bible_add_ref", p_token=TOKEN, p_entry=b["entry_id"], p_path=fr["path"], p_cut=code,
                                    p_ep=int((ctx.get("episode") or {}).get("number") or 0) or None)
                                b["refs"] = [{"path": fr["path"], "cut": code}] + [r for r in (b.get("refs") or []) if r.get("path") != fr["path"]][:5]
                                b["temp_image"] = b.get("temp_image") or {"path": fr["path"]}
                                log(f"'{n}' 참고 사진 쌓음: {code} 장면 사진")
                            except Exception as ex:
                                log(f"'{n}' 참고 사진 저장 실패: {ex}")
            except Exception as ex:
                fr.update({"prompt": fprompt, "status": "failed", "error": str(ex)[:300]})
                problems.append(f"{'첫' if key == 'frame_first' else '끝'} 장면 사진 실패: {str(ex)[:160]}")
                progress(f"⚠ {code} {'첫' if key == 'frame_first' else '끝'} 장면 사진 실패 — {str(ex)[:200]}")
            c[key] = fr
        # 사전 감수: 영상감수자(사진 ↔ 바이블) + 감정감수자(목소리 ↔ 감정선)
        review = {}
        auto_rv = bool(gen.get("auto_review"))   # 대표 결정(11/25): 감수는 대표가 버튼으로 할 때만. 설정에서 켜면 예전처럼 자동
        if auto_rv and (frames or any(ln.get("analysis") for ln in lines)):
            progress(f"{code} 영상감수자·감정감수자 사전 감수")
            content = bible_ref_blocks(ctx, c.get("reference_names"))
            for key, jpg in frames.items():
                content += img_block(jpg, f"[{'첫' if key == 'frame_first' else '끝'} 장면 사진]")
            content.append({"type": "text", "text": "[컷 설계]\n" + json.dumps({k: c.get(k) for k in (
                "code", "seconds", "summary", "dialogue", "emotion", "expression_beats", "camera")}, ensure_ascii=False)
                + "\n\n[대사 미리 듣기 분석: 1초마다 크기(dBFS, 0에 가까울수록 큼)·높낮이(Hz)]\n"
                + json.dumps([{k: ln.get(k) for k in ("speaker", "text", "direction", "tags", "seconds", "analysis", "error")} for ln in lines], ensure_ascii=False)})
            system = (guide(ctx, "영상감수자") or "") + "\n\n" + (guide(ctx, "감정감수자") or "") + f"""

[시리즈 바이블]
{bible_text(ctx)}

[지금 할 일: 영상을 만들기 전 사전 감수]
- 영상감수자: 장면 사진의 얼굴이 바이블 기준 사진과 같은 사람인가, 의상·소품·배경이 바이블·설계와 같은가, 첫 표정·자세가 감정 시작점에 맞는가, 화면 글자·왜곡이 없는가.
- 감정감수자: 대사 미리 듣기의 크기·높낮이 흐름이 지시(direction)와 감정선대로 움직이는가(예: '점점 커짐'이면 뒤로 갈수록 dB가 올라야 함), 같은 인물 목소리 높이가 바이블·다른 대사와 비슷한가, 대사 길이가 컷 안에 들어가는가.
- 고칠 점은 감독이 프롬프트·사진 지시·목소리 태그에 바로 옮길 수 있는 문장으로.
[답 형식]
<json>{{"video": {{"verdict": "pass|fix", "issues": [""], "fix_prompt": "사진 프롬프트를 이렇게"}},
 "emotion": {{"verdict": "pass|fix", "issues": [""], "fix_tags": [{{"line": 0, "tags": "[whispers] 같은 영어 감정 태그", "direction": "한국어 지시"}}]}},
 "summary": "대표용 한두 줄"}}</json>"""
            try:
                text, _ = claude(gen.get("claude_reviewer") or "claude-sonnet-5-5", system, content, max_tokens=2500, stage="keyframe_review",
                                 episode_id=ep, scene_no=c["scene_no"], cut_code=code, note="사진·목소리 사전 감수")
                review = pick_json(text)
            except Exception as ex:
                review = {"summary": f"사전 감수 실패: {ex}"}
        # 한 번은 스스로 고친다: 감정 태그 → 목소리 다시, 사진 프롬프트 → 사진 다시 (그래도 안 되면 대표 확인)
        fixed = []
        if (review.get("emotion") or {}).get("verdict") == "fix" and not p.get("second_pass"):
            for ft in review["emotion"].get("fix_tags") or []:
                i = inum(ft.get("line") or 0)
                if 0 <= i < len(lines):
                    lines[i]["tags"] = ft.get("tags") or lines[i].get("tags")
                    lines[i]["direction"] = ft.get("direction") or lines[i].get("direction")
                    fixed.append("목소리")
        if (review.get("video") or {}).get("verdict") == "fix" and not p.get("second_pass") and review["video"].get("fix_prompt"):
            for key in frames:
                c[key]["prompt"] = review["video"]["fix_prompt"]
            fixed.append("사진")
        status = "ready"
        if fixed:
            status = "fix"
        elif problems or any((review.get(k) or {}).get("verdict") == "fix" for k in ("video", "emotion")):
            status = "fix" if p.get("second_pass") else "fix"
        rpc("agent_update_cut", p_token=TOKEN, p_id=c["id"], p={
            "voice_lines": lines, "frame_first": c.get("frame_first") or {}, "frame_last": c.get("frame_last") or {},
            **({"staging": {**(c.get("staging") or {}), "shot": sh}} if nar_changed else {}),
            "prep_review": {**review, "problems": problems, "auto_fixed": fixed}, "prep_status": status})
        for jpg in frames.values():
            try:
                os.remove(jpg)
            except OSError:
                pass
        if fixed and not p.get("second_pass"):
            rpc("agent_add_task", p_token=TOKEN, p={"kind": "prep_cut", "episode_id": ep, "scene_no": c["scene_no"], "cut_id": c["id"],
                                                   "payload": {"force": True, "second_pass": True, "auto_retry": bool(p.get("auto_retry"))}})
        elif p.get("auto_retry"):
            # 자동 재시도: 대표가 설정에서 미리 승인한 횟수 안이면 바로 다시 생성(한도는 DB가 확인)
            try:
                rpc("agent_update_cut", p_token=TOKEN, p_id=c["id"], p={"status": "approved"})
                rpc("agent_add_task", p_token=TOKEN, p={"kind": "generate", "episode_id": ep, "scene_no": c["scene_no"], "cut_id": c["id"],
                                                       "payload": {"auto_retry": True}})
                log(f"{code} 자동 재시도: 다시 생성합니다")
            except Exception as ex:
                rpc("agent_update_cut", p_token=TOKEN, p_id=c["id"], p={"status": "designed"})
                log(f"{code} 자동 재시도 못 함(대표 승인 필요): {ex}")
        elif (c.get("staging") or {}).get("auto_go") and c.get("status") in ("designed", "failed"):
            # 대표가 '영상까지 맡김'으로 지시한 설계(그 지시로 승인됨): 사진·목소리 준비가 끝나면 바로 생성한다
            try:
                rpc("agent_update_cut", p_token=TOKEN, p_id=c["id"], p={"status": "approved"})
                rpc("agent_add_task", p_token=TOKEN, p={"kind": "generate", "episode_id": ep, "scene_no": c["scene_no"], "cut_id": c["id"],
                                                       "payload": {"auto_go": True}})
                log(f"{code} 대표가 맡긴 제작: 준비 끝 → 바로 생성")
            except Exception as ex:
                rpc("agent_update_cut", p_token=TOKEN, p_id=c["id"], p={"status": "designed"})
                log(f"{code} 바로 생성 못 함(대표 승인 필요): {ex}")
        why = "; ".join(problems)[:200] if problems else ("감수 지적: " + str(review.get("summary") or "")[:120] if status == "fix" else "")
        progress(f"{code} 준비 끝 — {'다시 준비' if fixed else PREP_KO.get(status, status)}" + (f" ({why})" if why else "") + (" · 앞 컷에서 이어 시작이라 사진 없음" if chained else ""))
        return f"{code}:{'다시 준비' if fixed else status}" + (f" ({why})" if why else "")

    def safe_one(c):
        try:
            return prep_one(c)
        except Exception as ex:   # 컷 하나가 실패해도 '준비 중'에 멈춰 두지 않고 원인과 함께 '실패'로
            log(f"컷 준비 실패 {c.get('code')}: {ex}\n{traceback.format_exc()}")
            try:
                rpc("agent_update_cut", p_token=TOKEN, p_id=c["id"], p={"prep_status": "failed", "prep_review": {"summary": f"준비 실패: {str(ex)[:300]}", "problems": [str(ex)[:200]]}})
            except Exception:
                pass
            if is_transient(str(ex)) and len(cuts) == 1:
                raise   # 컷 하나짜리 일은 일시적 문제면 대기열이 알아서 다시
            progress(f"⚠ {c.get('code')} 준비 실패 — {str(ex)[:200]}")
            return f"{c.get('code')}:failed ({str(ex)[:160]})"

    # 컷마다 대사·사진·감수를 3개씩 동시에(예전엔 씬 전체를 한 컷씩 차례로 해서 45분을 넘기기도 함)
    done = parallel([(lambda c=c: safe_one(c)) for c in cuts], workers=3)
    err = next((d for d in done if isinstance(d, Exception)), None)
    if err:
        raise err
    ready = sum(1 for d in done if d.split(" (")[0].endswith(":ready"))
    if not t.get("cut_id") or p.get("second_pass"):
        notify(f"{enum}화 컷 준비 {ready}/{len(done)}", "제작 탭에서 장면 사진을 보고 대사를 들어 본 뒤 생성 승인을 눌러 주세요")
    bad = [d for d in done if not d.split(" (")[0].endswith(":ready")]
    return f"컷 준비 {len(done)}개: 준비됨 {ready}" + (f" · 확인 필요 {len(bad)} — " + " / ".join(bad) if bad else "")


def inflight_take(cut, max_hours=3):
    """이 컷에서 Higgsfield에 이미 맡겼는데 결과를 아직 받지 못한 테이크(재시작·끊김으로 놓친 것)."""
    if cut.get("status") != "generating":
        return None
    for k in reversed(cut.get("takes") or []):
        if not k.get("request_id"):
            continue
        c = ts_of(k.get("created_at"))
        age = time.time() - c if c else 0
        if age > max_hours * 3600:
            return None
        if k.get("status") in ("submitted", "in_progress"):
            return k
        if k.get("status") == "completed" and k.get("remote_url") and not k.get("files") and not k.get("verdict"):
            return k
        return None   # 가장 최근 테이크가 이미 끝났으면(실패·보관 등) 새로 생성
    return None


@task("generate")
def t_generate(t):
    """영상 생성. 끝까지 못 가면 컷을 '생성 중'에 묶어 두지 않는다: 일시적 문제는 다시(이미 맡긴 요청을 이어서), 그 밖엔 실패로."""
    try:
        return _generate(t)
    except Retry:
        raise
    except Exception as e:
        if is_transient(str(e)) and (t.get("attempts") or 1) < 4:
            raise   # run_task가 잠시 뒤 다시 맡김 → inflight_take로 이어서
        try:
            cut = rpc("agent_get_cut", p_token=TOKEN, p_id=t["cut_id"]) or {}
            if cut.get("status") in ("generating", "approved"):
                k = inflight_take(cut)
                if k:
                    rpc("agent_save_take", p_token=TOKEN, p={"id": k["id"], "status": "failed", "error": str(e)[:300]})
                    set_cost_outcome([k.get("cost_event_id")], "failed", str(e)[:200], "tool")
                rpc("agent_update_cut", p_token=TOKEN, p_id=cut["id"], p={"status": "failed"})
        except Exception as ex:
            log(f"생성 실패 정리 실패: {ex}")
        raise


def owner_approved(cut_id):
    """지금 이 컷이 대표 승인 상태인지(승인됨·생성 중). 감독이 고친 뒤 승인을 지우지 않으려고 저장 직전에 다시 읽는다."""
    try:
        return (rpc("agent_get_cut", p_token=TOKEN, p_id=cut_id) or {}).get("status") in ("approved", "generating")
    except Exception:
        return False


def _generate(t):
    cut = rpc("agent_get_cut", p_token=TOKEN, p_id=t["cut_id"])
    if not cut:
        raise RuntimeError("컷을 찾지 못했습니다")
    if (t.get("payload") or {}).get("after_director") and cut.get("fix_request"):   # '보완해서 다시 만들기': 감독이 보완을 끝낼 때까지 기다렸다가 만든다
        try:
            w_dir = time.time() - datetime.fromisoformat(str(t.get("created_at")).replace("Z", "+00:00")).timestamp()
        except Exception:
            w_dir = 0
        if w_dir > 25 * 60:
            rpc("agent_update_cut", p_token=TOKEN, p_id=cut["id"], p={"status": "designed"})
            raise RuntimeError("감독 보완이 25분 넘게 끝나지 않아 생성을 멈췄습니다(감독 일이 실패했을 수 있음). 제작 탭에서 확인하고 다시 눌러 주세요")
        raise Retry(30, "감독이 보완하는 중 — 끝나면 바로 만듭니다")
    if cut["status"] in ("designed",) and (t.get("payload") or {}).get("after_director"):
        # 대표가 클릭으로 승인한 '감독 보완 뒤 생성' 일 — 감독이 상태를 '설계됨'으로 되돌렸어도 대표 승인은 유효하다
        rpc("agent_update_cut", p_token=TOKEN, p_id=cut["id"], p={"status": "approved"})
        cut["status"] = "approved"
        log(f"{cut.get('code')} 대표 승인 유지 — 감독 보완이 끝나 바로 만듭니다")
    if cut["status"] not in ("approved", "generating"):
        return f"생성 승인 상태가 아니어서 건너뜀 ({cut['status']})"
    # 감독이 고친 뒤 장면 사진을 다시 만드는 중이면 기다린다(예전엔 새 사진이 나오기 전에 옛 사진·사진 없이 만들어 고친 보람이 없었다)
    if cut.get("prep_status") in ("none", "preparing") and not cut.get("continue_prev") and not is_ms(cut) and waited(t) < 20 * 60:
        raise Retry(30, "장면 사진을 다시 준비하는 중 — 끝나면 바로 만듭니다")
    ep = cut["episode_id"]
    ctx = rpc("agent_context", p_token=TOKEN, p_episode=ep, p_version=cut.get("script_version_id"))
    gen = (ctx.get("settings") or {}).get("generation") or {}
    res = cut.get("resolution") or gen.get("resolution", "480p")
    song_note = ""
    if is_ms(cut):   # 새 방식: 첫 프레임 없이 참고 사진(인물 시트·소품·장소)+참고 소리(승인 목소리)로 한 번에 여러 샷
        vm = ms_model(gen)   # 12/16: 설정에서 고른 모델(Seedance 2.5 · Kling 4.0 · Happy Wan)
        if res not in vm["res"]:
            res = vm["res"][0]
        first_url, last_url = None, None
        kind, route = "ref", vm["routes"]["ref"]
        if inflight_take(cut):
            body, refs = {"prompt": cut.get("prompt") or "", "duration": int(cut["seconds"])}, []
        else:
            body, refs = ms_body(t, ctx, cut, gen, res)
            body = ms_adapt(vm, body)
            res = body["resolution"]
            if not body.get("image_urls"):   # 인물·장소·소품 사진이 하나도 없는 컷(예: 밤하늘·추락): 참고→영상은 사진이 꼭 있어야 해서 글→영상으로(12/11 무한 실패)
                kind, route = "t2v", vm["routes"]["t2v"]
                body.pop("image_urls", None); body.pop("audio_urls", None); body.pop("elements", None)
                if vm["key"] == "seedance-2.5":
                    body["output_format"] = "mp4"
                progress(f"{cut['code']} 참고 사진 없음 — 글로만 만듭니다(text-to-video)")
        song_note = f" · 샷 {len((cut.get('staging') or {}).get('shots') or [])}개"
    else:
        refs, first_url, last_url = [], None, None
        # 앞 컷에서 이어 시작: 통과한 앞 컷의 실제 마지막 장면을 첫 장면으로
        if cut.get("continue_prev"):
            try:
                prev = next((x for x in rpc("agent_list_cuts", p_token=TOKEN, p_episode=ep, p_scene=cut["scene_no"]) or []
                             if x["cut_no"] == cut["cut_no"] - 1 and x.get("best_take_id")), None)
                waiting = next((x for x in rpc("agent_list_cuts", p_token=TOKEN, p_episode=ep, p_scene=cut["scene_no"]) or []
                                if x["cut_no"] == cut["cut_no"] - 1 and not x.get("best_take_id") and x.get("status") in ("approved", "generating", "reviewing")), None)
                if waiting and waited(t) < 30 * 60:
                    raise Retry(600, f"앞 컷 {waiting.get('code')}이 끝나면 그 마지막 장면에서 이어 시작합니다")
                if prev:
                    ptk = rpc("agent_get_take", p_token=TOKEN, p_id=prev["best_take_id"])
                    src = take_source(prev["best_take_id"], ptk)
                    lastjpg = os.path.join(HOME, "work", f"last_{prev['id']}.jpg")
                    ff("-sseof", "-0.1", "-i", src, "-frames:v", "1", "-q:v", "2", lastjpg)
                    sid = ((ctx.get("series") or {}).get("id")) or "series"
                    pth = storage_upload(f"{sid}/chain/{prev['id']}_{uuid.uuid4().hex[:6]}.jpg", lastjpg, "image/jpeg")
                    first_url = storage_signed_url("takes", pth, 7200)
                    progress(f"{cut['code']} 앞 컷({prev.get('code')}) 마지막 장면에서 이어 시작")
            except Retry:
                raise
            except Exception as ex:
                log(f"앞 컷 이어 붙이기 실패, 첫 장면 사진 사용: {ex}")
        if not first_url and (cut.get("frame_first") or {}).get("path"):
            first_url = storage_signed_url("takes", cut["frame_first"]["path"], 7200)
        if cut.get("use_end_frame") and (cut.get("frame_last") or {}).get("path"):
            last_url = storage_signed_url("takes", cut["frame_last"]["path"], 7200)
        if not first_url:
            imgs = {b["name"]: b.get("images") or [] for b in (ctx.get("bible") or [])}
            for n in cut.get("reference_names") or []:
                for pth in imgs.get(n, [])[:1]:
                    try:
                        refs.append(storage_signed_url("bible", pth, 7200))
                    except Exception as ex:
                        log(f"참고 사진 주소 실패({n}): {ex}")
            refs = refs[:4]
        vm = VIDEO_MODELS.get(gen.get("video_model") or "seedance-2.5", VIDEO_MODELS["seedance-2.5"])
        if res not in vm["res"]:
            res = vm["res"][0]
        if not first_url and refs and "ref" not in vm["routes"]:
            refs = []   # 참고 사진 방식이 없는 모델(예: Kling)은 글로만
        kind = "i2v" if first_url else "ref" if refs else "t2v"
        route = vm["routes"][kind]
        if vm["key"] == "kling-4.0":
            body = {"prompt": tidy_prompt(cut["prompt"]), "duration": int(cut["seconds"]), "resolution": res}
            if kind == "t2v":
                body["aspect_ratio"] = gen.get("aspect_ratio", "9:16")
        else:
            body = {"prompt": tidy_prompt(cut["prompt"]), "duration": int(cut["seconds"]), "resolution": res,
                    "generate_audio": bool(gen.get("audio", True))}
            if route == "text-to-video":   # output_format은 글→영상만 받는다(사진→영상·참고→영상은 모르는 칸이 있으면 422로 거절)
                body["output_format"] = "mp4"
            if route != "image-to-video":
                body["aspect_ratio"] = gen.get("aspect_ratio", "9:16")
        if first_url:
            body["image_url"] = first_url
            if last_url:
                body["end_image_url"] = last_url
        elif refs:
            body["image_urls"] = refs
            if has_place_ref(ctx, cut.get("reference_names")):   # 참고 사진으로 만들 때: 장소 사진은 무드만, 구도는 프롬프트대로
                body["prompt"] = body["prompt"].rstrip() + PLACE_MOOD_NOTE
        body["prompt"] = realtime_prompt(body.get("prompt") or "", ctx, cut)
        cut = {**cut, "prompt": realtime_prompt(cut.get("prompt") or "", ctx, cut)}
        song_note = ""
        sg_shot = (shot_of(cut) or {}).get("song") if shot_of(cut) else None
        if sg_shot and "ref" in vm["routes"] and not inflight_take(cut):
            # 노래하는 쇼트(대표 결정 12/1): 곡의 배정 구간을 잘라 Seedance 참고 소리(@Audio1)로 넣어 입 모양을 맞춘다 — 참고 방식에서만 소리를 받는다
            song = next((x for x in songs_of(ep) if str(x.get("id")) == str(sg_shot.get("song_id"))), None)
            if not song:
                raise RuntimeError(f"{cut['code']}: 배정된 노래(song_id {sg_shot.get('song_id')})가 없거나 아직 가사 시각을 받아 적는 중입니다")
            f0, t0 = float(sg_shot["from"]), float(sg_shot["to"])
            dur = max(4, min(15, int(round(t0 - f0))))
            t0 = f0 + dur
            work = os.path.join(HOME, "work", f"sg_{cut['id'][:8]}")
            os.makedirs(work, exist_ok=True)
            try:
                src = os.path.join(work, "src")
                fetch_to(storage_signed_url("takes", song.get("vocal_path") or song["path"], 1800), src)
                seg = os.path.join(work, "seg.mp3")
                ff("-ss", f"{f0:.2f}", "-t", f"{dur:.2f}", "-i", src, "-vn", "-ac", "2", "-ar", "44100", "-b:a", "192k", seg)
                sid0 = ((ctx.get("series") or {}).get("id")) or "series"
                spath = storage_upload(f"{sid0}/songseg/{cut['code']}_{int(f0 * 100)}_{int(t0 * 100)}_{uuid.uuid4().hex[:6]}.mp3", seg, "audio/mpeg")
            finally:
                shutil.rmtree(work, ignore_errors=True)
            lyr = " / ".join(ln.get("text", "") for ln in song.get("lines") or [] if float(ln.get("e") or 0) > f0 + 0.2 and float(ln.get("s") or 0) < t0 - 0.2)
            imgs = ([first_url] if first_url else []) + [u for u in refs if u != first_url]
            if not imgs:
                imgs = refs
            kind, route = "ref", vm["routes"]["ref"]
            body = {"prompt": tidy_prompt(cut["prompt"]).rstrip() + (
                        "\nOPENING FRAME: Start exactly from @Image1 (same framing, person, wardrobe, light)." if first_url else "") +
                        f"\nSINGING: The singer sings this part of the song, lip-synced exactly to @Audio1 — mouth shapes, breaths and phrasing follow @Audio1 word by word."
                        + (f' Lyrics: "{lyr}".' if lyr else "") + " @Audio1 is the only music; no other background music.",
                    "duration": dur, "resolution": res, "generate_audio": True, "aspect_ratio": gen.get("aspect_ratio", "9:16"),
                    "image_urls": imgs[:9], "audio_urls": [storage_signed_url("takes", spath, 7200)]}
            first_url, last_url, refs = None, None, imgs
            cut = {**cut, "seconds": dur}
            song_note = f" · 노래 {f0:.1f}~{t0:.1f}초"
    pmodel = f"{vm['key']}-{kind}-{res}"
    inflight = inflight_take(cut)
    if inflight:
        # 재시작·끊김 뒤 다시 집힌 일: 이미 Higgsfield에 맡긴 요청을 이어서 기다린다(같은 컷을 두 번 결제하지 않게)
        take_id, rid, cost_id = inflight["id"], inflight["request_id"], inflight.get("cost_event_id")
        status_url = f"https://api.higgsfield.ai/requests/{rid}/status"
        progress(f"{cut['code']} 이미 맡긴 생성 요청을 이어서 기다립니다(새로 결제하지 않음)")
    else:
        rpc("agent_update_cut", p_token=TOKEN, p_id=cut["id"], p={"status": "generating"})
        progress(f"{cut['code']} {vm['name']} {res} {cut['seconds']}초 생성 요청 · " + ("첫 장면 사진" + (" + 끝 장면" if last_url else "") if first_url else f"참고 사진 {len(refs)}장" if refs else "글로만") + song_note)
        # 같은 컷·같은 시도·같은 프롬프트면 같은 열쇠: 응답을 못 받고 다시 보내도 Higgsfield가 같은 요청으로 처리(두 번 결제 방지)
        idem = f"nyx-{cut['id']}-{len(cut.get('takes') or []) + 1}-{uuid.uuid5(uuid.NAMESPACE_URL, json.dumps({k: v for k, v in body.items() if 'url' not in k}, sort_keys=True) + route
                 + str((cut.get("frame_first") or {}).get("path") if first_url else "") + str((cut.get("frame_last") or {}).get("path") if last_url else "")
                 + ("refs" + str(len(refs)) if not first_url and refs else "") + song_note).hex[:12]}"   # 서명 주소는 매번 달라 빼고, 대신 사진 파일 경로를 넣는다(사진이 바뀌었는데 같은 열쇠라 422가 나던 문제)
        try:
            code, data = http_json(f"https://api.higgsfield.ai/{vm['base']}/{route}",
                                   {**hf_auth_headers(), "Content-Type": "application/json", "Accept": "application/json", "Idempotency-Key": idem},
                                   "POST", body, timeout=120)
        except Exception as ex:   # 응답이 끊김: 같은 열쇠로 잠시 뒤 다시 보낸다
            raise Retry(60, f"생성 요청 응답이 끊겨 1분 뒤 같은 요청으로 다시 확인합니다({type(ex).__name__})")
        if code in (429, 500, 502, 503, 504) and waited(t) < 2 * 3600:   # 대기열이 꽉 참·서버 오류: 실패로 끝내지 않고 기다렸다 다시
            raise Retry(90 if code == 429 else 60, f"Higgsfield가 붐벼요({code}). 잠시 뒤 자동으로 다시 요청합니다")
        if code not in (200, 201, 202) or not isinstance(data, dict):
            rpc("agent_update_cut", p_token=TOKEN, p_id=cut["id"], p={"status": "failed"})
            raise RuntimeError(f"생성 요청 실패 {code}: {str(data)[:300]}")
        rid = data.get("request_id") or data.get("id")
        if not rid:
            rpc("agent_update_cut", p_token=TOKEN, p_id=cut["id"], p={"status": "failed"})
            raise RuntimeError(f"생성 요청 번호를 받지 못했습니다: {str(data)[:300]}")
        status_url = data.get("status_url") or f"https://api.higgsfield.ai/requests/{rid}/status"
        cost_id = log_cost("video", "higgsfield", pmodel, {"seconds": int(cut["seconds"])}, episode_id=ep, scene_no=cut["scene_no"],
                           cut_id=cut["code"], attempt_no=len(cut.get("takes") or []) + 1, outcome="pending", job_id=t["id"],
                           note=f"{vm['name']} {route} {res}")
        take_id = rpc("agent_save_take", p_token=TOKEN, p={"cut_id": cut["id"], "model": f"{vm['base']}/{route}", "resolution": res,
                                                            "seconds": int(cut["seconds"]), "request_id": rid, "status": "submitted",
                                                            "cost_event_id": cost_id, "usd": estimate_usd("higgsfield", pmodel, {"seconds": int(cut["seconds"])})})
    deadline, last, st = time.time() + 40 * 60, None, {}
    if inflight and inflight.get("status") == "completed" and inflight.get("remote_url"):
        st, deadline = {"status": "completed", "_url": inflight["remote_url"]}, 0   # 이미 끝났고 받기만 남음
    while time.time() < deadline:
        time.sleep(10)
        try:
            c2, st = http_json(status_url, {**hf_auth_headers(), "Accept": "application/json"}, timeout=60)
        except Exception as ex:
            log(f"상태 확인 실패(다시 시도): {ex}")
            continue
        s = (st or {}).get("status") if isinstance(st, dict) else None
        if s != last:
            progress(f"{cut['code']} 생성 상태: {s}")
            last = s
            if s in ("queued", "in_progress"):
                rpc("agent_save_take", p_token=TOKEN, p={"id": take_id, "status": "in_progress" if s == "in_progress" else "submitted"})
        if s in ("completed", "failed", "nsfw", "canceled"):
            break
    s = (st or {}).get("status") if isinstance(st, dict) else None
    if s != "completed":
        rpc("agent_save_take", p_token=TOKEN, p={"id": take_id, "status": s if s in ("failed", "nsfw", "canceled") else "failed",
                                                 "error": f"생성 {s or '시간 초과'}: {str(st)[:300]}"})
        rpc("agent_update_cut", p_token=TOKEN, p_id=cut["id"], p={"status": "failed"})
        set_cost_outcome([cost_id], "failed", f"생성 {s or '시간 초과'}", "tool")
        notify(f"{cut['code']} 생성 실패", f"상태: {s or '40분 시간 초과'}. 제작 탭에서 감독에게 수정 요청하거나 다시 승인해 주세요", "warning")
        # 다시 만들어야 하는 컷: 홈·제작·편집·지시 탭의 재제작 승인 요청으로도 올린다(대표 승인 뒤 감독 보완 → 생성)
        if s == "nsfw":
            request_remake(cut.get("episode_id"), cut, "영상 생성 실패(안전 검사)", "Seedance 안전 검사(nsfw)에 걸려 영상이 만들어지지 않았습니다(내용 오판일 수 있음)",
                           "영상 안전 검사(nsfw)에 걸렸다. 몸·피부·체형·어두운 실루엣과 그림자 등 오해받을 만한 표현을 중립적으로 순화해 다시 쓴다. "
                           "구도·동작·연결·길이는 그대로.", kind="quality")
        else:
            request_remake(cut.get("episode_id"), cut, "영상 생성 실패", f"영상 생성이 끝나지 않았습니다({s or '40분 시간 초과'}) — 서버 쪽 일시 문제일 수 있음",
                           "생성 서버 실패로 영상이 없다. 프롬프트는 크게 바꾸지 말고 같은 연출로 다시 만든다.", kind="quality")
        raise RuntimeError(f"생성 {s or '시간 초과'}")
    url = st.get("_url") or find_video_url(st)
    if not url:
        raise RuntimeError(f"완료됐지만 영상 주소를 찾지 못했습니다: {str(st)[:300]}")
    rpc("agent_save_take", p_token=TOKEN, p={"id": take_id, "status": "completed", "remote_url": url})
    take = rpc("agent_get_take", p_token=TOKEN, p_id=take_id)
    progress(f"{cut['code']} 영상 받는 중")
    tmp = os.path.join(HOME, "work", f"{take_id}.mp4")
    fetch_to(url, tmp)
    files = save_local_package(take, tmp)
    tmp_raw = tmp
    if not is_ms(cut):   # 새 방식은 Seedance가 승인 목소리(참고 소리)로 만든 대사를 그대로 쓴다
        tmp = apply_dialogue_tool(ctx, gen, cut, files, tmp, ep)
    # 대시보드에서 보는 미리보기: 원본(소리 포함)·포스터
    sid = ((take.get("episode") or {}).get("series_id")) or "series"
    base = f"{sid}/E{int(take['episode']['number']):02d}/S{int(cut['scene_no']):02d}/C{int(cut['cut_no']):02d}_t{take['take_no']}_{uuid.uuid4().hex[:6]}"
    pub = {}
    try:
        poster = os.path.join(HOME, "work", f"{take_id}.jpg")
        ff("-ss", "1", "-i", tmp, "-frames:v", "1", "-vf", "scale=360:-2", poster)
        pub["poster"] = storage_upload(base + ".jpg", poster, "image/jpeg")
        os.remove(poster)
    except Exception as ex:
        log(f"포스터 실패: {ex}")
    try:
        if files.get("voice"):
            va = os.path.join(HOME, "work", f"{take_id}.m4a")
            ff("-i", files["voice"], "-c:a", "aac", "-b:a", "96k", va)
            pub["voice_preview"] = storage_upload(base + "_voice.m4a", va, "audio/mp4")
            os.remove(va)
    except Exception as ex:
        log(f"대사 미리듣기 실패: {ex}")
    if os.path.getsize(tmp) < 48 * 1024 * 1024:
        pub["preview"] = storage_upload(base + ".mp4", tmp, "video/mp4")
    else:
        log("영상이 커서 미리보기 올리기를 건너뜀(로컬·윈도우에는 저장됨)")
    rpc("agent_save_take", p_token=TOKEN, p={"id": take_id, "files": {**pub, PLATFORM: files}})
    if is_ms(cut):   # 대표 결정(12/15): 연출된 장소·배경은 장면 사진을 바이블에 쌓아 다음 화에서도 같은 공간으로
        try:
            ms_place_refs(ctx, cut, tmp_raw, base)
        except Exception as ex:
            log(f"장소 장면 사진 저장 실패: {ex}")
    # 제작에서 만든 목소리를 바이블에 저장(대표 결정): 한 사람만 말하는 컷의 대사 소리를 그 인물 카드에(처음 생긴 것만, 대표가 바꾼 것은 덮지 않음)
    if pub.get("voice_preview"):
        spk = {re.sub(r"\s*\(.*?\)\s*", "", (ln.get("speaker") or "")).strip() for ln in (cut.get("voice_lines") or parse_dialogue(cut.get("dialogue")))}
        spk.discard("")
        if len(spk) == 1:
            try:
                who, vp = next(iter(spk)), "takes:" + pub["voice_preview"]
                saved = rpc("agent_bible_voice_sample", p_token=TOKEN, p_episode=ep, p_name=who, p_path=vp)
                if not saved:   # 이미 있는데 그 파일이 지워졌으면(제작 초기화 등) 새 영상 목소리로 바꾼다
                    old = (rpc("agent_voice_of", p_token=TOKEN, p_episode=ep, p_name=who) or {}).get("voice_path") or ""
                    gone = False
                    if old.startswith("takes:"):
                        try:
                            storage_signed_url("takes", old[6:], 60)
                        except Exception:
                            gone = True
                    if gone:
                        saved = rpc("agent_bible_voice_sample_force", p_token=TOKEN, p_episode=ep, p_name=who, p_path=vp)
                if saved:
                    note = ""
                    try:
                        clone_voice(ep, who)
                        note = " · 내레이션도 이 목소리로 만들어집니다"
                    except Exception as ex:
                        log(f"목소리 복제 실패(바이블 저장은 됨): {ex}")
                    notify(f"{who} 목소리를 바이블에 저장", f"{cut['code']} 영상의 목소리를 인물 카드에 넣었습니다{note}(다른 컷 목소리로 바꾸려면 제작 탭 컷의 '이 목소리를 바이블에')")
            except Exception as ex:
                log(f"바이블 목소리 저장 실패: {ex}")
    try:   # 말끝 잘림 검사(비용 없음): 마지막 0.2초에도 말소리가 이어지면 Seedance가 대사 도중에 영상을 끝낸 것
        sp = speech_profile(tmp_raw)
        if sp and sp.get("cut"):
            last = ""
            try:
                stg = cut.get("staging") if isinstance(cut.get("staging"), dict) else {}
                sh = stg.get("shots") or (shot_of(cut) or {}).get("shots") or []
                ld = [d for s2 in sh for d in (s2.get("dialogue") or [])]
                last = (ld[-1].get("line") or "") if ld else ""
            except Exception:
                pass
            progress(f"{cut['code']} 끝에서 말이 잘린 것 같음(마지막 0.2초까지 말소리)")
            request_remake(ep, cut, "말끝 잘림 검사", f"영상 끝({sp['dur']:.1f}초)까지 말소리가 이어져 마지막 대사{f' “{last}”' if last else ''}의 끝이 잘린 것 같습니다",
                           "마지막 대사가 영상 끝에서 잘렸다. 마지막 샷의 대사를 더 짧게 하거나 조금 빠르게 말하게 하고, 마지막 말이 끝난 뒤 최소 1초는 "
                           "말 없이 표정·주변 소리로 머문다. 마지막 샷 길이는 대사 시간 + 1초 이상으로. 연출·다른 샷은 그대로.", kind="quality")
    except Exception as ex:
        log(f"말끝 잘림 검사 실패: {ex}")
    if gen.get("auto_video_review") is True:   # 대표 결정(12/3): 생성 뒤 영상 검수는 끈다(기본). 설정에서 켤 때만
        rpc("agent_update_cut", p_token=TOKEN, p_id=cut["id"], p={"status": "reviewing"})
        try:
            review_take(take_id, tmp)
        except Exception as ex:
            log(f"영상 감수 실패(대기열로 다시): {ex}")
            rpc("agent_add_task", p_token=TOKEN, p={"kind": "video_review", "episode_id": ep, "cut_id": cut["id"], "take_id": take_id})
    else:   # 대표 결정(11/25): 생성되면 바로 '생성됨'(이 테이크를 쓰는 컷). 영상·음성·감정 감수는 대표가 버튼으로 할 때만
        rpc("agent_update_cut", p_token=TOKEN, p_id=cut["id"], p={"status": "passed", "best_take_id": take_id})
        set_cost_outcome([take.get("cost_event_id")], "success", None, None)
        notify(f"{cut['code']} 영상 생성됨", "제작 탭에서 ▶ 영상 보기로 확인하고, 필요하면 영상·음성·감정 감수나 보완 요청을 눌러 주세요")
        try:
            auto_rough_cut(ep)
        except Exception as ex:
            log(f"가편집 자동 만들기 실패: {ex}")
    queue_store(take_id, ep, cut)
    if tmp != tmp_raw:
        try:
            os.remove(tmp_raw)
        except OSError:
            pass
    try:
        os.remove(tmp)
    except OSError:
        pass
    return f"{cut['code']} 생성 완료 · {files['folder']}"


def queue_store(take_id, ep, cut):
    if PLATFORM == "windows":
        return
    try:
        if rpc("agent_has_platform", p_token=TOKEN, p_platform="windows"):
            rpc("agent_add_task", p_token=TOKEN, p={"kind": "store", "platform": "windows", "episode_id": ep, "cut_id": cut["id"], "take_id": take_id})
    except Exception as ex:
        log(f"윈도우 보관 작업 등록 실패: {ex}")


# ---------------- 영상감수자(최종감수 겸) + 평가(점수는 코드로)
WEIGHTS = {"anatomy": 0.2, "face_consistency": 0.15, "costume_background": 0.1, "expression_changes": 0.12, "gesture_action": 0.12, "pace": 0.08, "emotion": 0.08,
           "motion_quality": 0.08, "prompt_match": 0.07, "voice_emotion": 0.12, "voice_consistency": 0.08}


def inum(v, default=0):
    """'7', 7, 'S#7-1', '7-2', None → 정수(첫 숫자). AI가 번호를 글자로 써도 작업이 멈추지 않게."""
    if isinstance(v, bool):
        return default
    if isinstance(v, int):
        return v
    if isinstance(v, float):
        return int(v)
    m = re.search(r"\d+", str(v or ""))
    return int(m.group(0)) if m else default


def num(v):
    """'85점', '85/100', None 같은 값을 숫자로(못 읽으면 None)."""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    m = re.search(r"-?\d+(?:\.\d+)?", str(v))
    return float(m.group(0)) if m else None


def review_take(take_id, local_mp4=None):
    take = rpc("agent_get_take", p_token=TOKEN, p_id=take_id)
    cut = take["cut"]
    ep = cut["episode_id"]
    ctx = rpc("agent_context", p_token=TOKEN, p_episode=ep, p_version=cut.get("script_version_id"))
    model = setting(ctx, "generation", "claude_reviewer", "claude-sonnet-5-5")
    src = local_mp4
    if not src or not os.path.exists(src):
        src = os.path.join(HOME, "work", f"{take_id}.mp4")
        if not os.path.exists(src):
            prev = (take.get("files") or {}).get("preview")
            if prev:
                fetch_to(storage_signed_url("takes", prev, 900), src)
            elif take.get("remote_url"):
                fetch_to(take["remote_url"], src)
            else:
                raise RuntimeError("감수할 영상 파일이 없습니다")
    progress(f"{cut['code']} 영상감수자가 장면을 1초 간격으로 보는 중")
    fdir = os.path.join(HOME, "work", f"frames_{take_id}")
    os.makedirs(fdir, exist_ok=True)
    ff("-i", src, "-vf", "fps=2,scale=512:-2", "-frames:v", "16", "-q:v", "4", os.path.join(fdir, "f_%02d.jpg"))   # 0.5초 간격(손·소품 중복은 순간에 생긴다)
    frames = sorted(glob.glob(os.path.join(fdir, "f_*.jpg")))
    content = []
    for i, fp in enumerate(frames):
        with open(fp, "rb") as f:
            content.append({"type": "text", "text": f"{i / 2:.1f}초"})
            content.append({"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": base64.b64encode(f.read()).decode()}})
    shutil.rmtree(fdir, ignore_errors=True)
    sound = None
    if has_audio(src):
        try:
            progress(f"{cut['code']} 감정감수자가 소리를 분석하는 중(받아쓰기·크기·높낮이)")
            wav = os.path.join(HOME, "work", f"aud_{take_id}.wav")
            ff("-i", src, "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", wav)
            text_heard, words = "", []
            try:
                text_heard, words = stt_words(wav, setting(ctx, "generation", "stt_model", "scribe_v1"))
                log_cost("audio", "elevenlabs", "speech-to-text", {"seconds": cut.get("seconds")}, episode_id=ep, scene_no=cut.get("scene_no"),
                         cut_id=cut.get("code"), outcome="success", note="영상 소리 받아쓰기")
            except Exception as ex:
                log(f"받아쓰기 실패(크기·높낮이로만 감수): {ex}")
            sound = {"heard_text": text_heard, "words": words[:120], "curve": curve_summary(audio_curve(wav)),
                     "planned": [{k: ln.get(k) for k in ("speaker", "text", "direction", "tags", "analysis")} for ln in (cut.get("voice_lines") or [])]}
            os.remove(wav)
        except Exception as ex:
            log(f"소리 분석 실패: {ex}")
    if sound:
        content.append({"type": "text", "text": "[영상 소리 분석 — 감정감수자용]\n들린 대사(받아쓰기): " + (sound["heard_text"] or "(실패)")
                        + "\n단어별 시간: " + json.dumps(sound["words"], ensure_ascii=False)
                        + "\n1초마다 크기(dBFS)·높낮이(Hz): " + json.dumps(sound["curve"], ensure_ascii=False)
                        + "\n컷 설계 때 승인된 대사 미리 듣기(목표): " + json.dumps(sound["planned"], ensure_ascii=False)})
    content.append({"type": "text", "text": "[컷 설계]\n" + json.dumps({k: cut.get(k) for k in (
        'code', 'seconds', 'summary', 'dialogue', 'emotion', 'expression_beats', 'camera', 'reference_names', 'prompt')}, ensure_ascii=False)})
    system = (guide(ctx, "영상감수자", "감정감수자") or "너는 영상감수자다.") + f"""

[시리즈 바이블]
{bible_text(ctx)}

[감독 교훈]
{lessons_text(ctx)}

[이번 역할: 검사원 — 대표 결정(2026-11-30). 판정·수정 방향은 감독이 정한다. 너는 사실만 정확히 보고한다]
0.5초 간격 장면 사진과 컷 설계를 비교한다. 장면마다 아래를 직접 세고 확인해 '무엇이 몇 초에 어떻게' 보였는지 적는다:
- 사람 수(설계와 같은가, 같은 인물이 둘인가), 사람마다 팔·손·손가락 개수, 몸이 합쳐지거나 꼬였는가
- 손 좌우: 보이는 손이 왼손인지 오른손인지(엄지 위치·손등/손바닥·팔이 어느 어깨에서 오는지로 판단). 한 사람에게 같은 쪽 손이 둘이면 치명
- 소품 개수·모양(두 개가 되거나 생기거나 사라지는가), 의상·머리·얼굴이 바이블·설계와 같은가
- 화면 가장자리가 얼굴 가운데(눈·코·입)를 지나가 얼굴이 잘려 보이는가(미완성 화면) — 치명
- 시작이 굳어 있는가(첫 0.5초와 1초가 같음), 끝에서 동작이 멈추는가, 깜빡임·녹아내림·AI 티
- 시선 방향·몸 방향이 설계(왼쪽/오른쪽)와 같은가, 카메라 무빙이 설계와 같은가
- 소리 분석이 있으면: 들린 대사가 대본과 같은가, 다른 사람 목소리인가, 배경음악이 섞였는가(치명), 입 모양이 대사와 맞는가
severity: 치명(그대로 쓰면 시청자가 바로 알아챔) / 보통 / 가벼움. 추측하지 말고 본 것만.
scores(0~100)는 기록용으로 매긴다: anatomy, face_consistency, costume_background, expression_changes, gesture_action, pace, emotion, motion_quality, prompt_match, voice_emotion, voice_consistency.

[답 형식]
<json>{{"findings": [{{"t": "1.5초", "kind": "anatomy|hands_lr|face_crop|prop|face_identity|costume|background|direction|expression|motion|frozen|lip_sync|dialogue|music|other", "what": "본 사실(한국어)", "severity": "치명|보통|가벼움"}}],
 "scores": {{"anatomy": 0, "face_consistency": 0, "costume_background": 0, "expression_changes": 0, "gesture_action": 0, "pace": 0, "emotion": 0, "motion_quality": 0, "prompt_match": 0, "voice_emotion": 0, "voice_consistency": 0}},
 "summary": "본 것 요약 한두 줄",
 "lessons": [{{"fingerprint": "", "category": "face|costume|location|prop|continuity|expression|emotion_tone|dialogue|camera|motion|prompt|other", "problem": "", "rule": "", "bad_example": "", "severity": "보통|치명"}}]}}</json>"""
    text, rcost = claude(model, system, content + [{"type": "text", "text": "답은 <json> 하나만. findings는 실제로 본 결함만(최대 12개, 한 줄씩), lessons는 새로 배울 것이 있을 때만 0~2개."}],
                         max_tokens=10000, stage="video_review", episode_id=ep,
                         scene_no=cut.get("scene_no"), cut_code=cut.get("code"), note="검사원: 영상·소리 사실 확인")
    try:
        rv = pick_json(text)
    except Exception:   # 비용(12/1): 예전엔 사진 16장을 다시 보내 다시 봤다(거의 매번). 이제 사진 없이 쓴 답만 형식에 맞춰 다시 정리
        text, rcost2 = claude("claude-haiku-5-5", "너는 형식 정리 담당이다. 받은 검사 기록을 내용을 바꾸지 말고 요청한 JSON 하나로만 옮긴다.",
                              "아래 검사 기록(잘렸을 수 있음)을 <json>{\"findings\": [{\"t\": \"\", \"kind\": \"\", \"what\": \"\", \"severity\": \"치명|보통|가벼움\"}], \"scores\": {}, \"summary\": \"\", \"lessons\": []}</json> 하나로 옮겨라.\n\n" + (text or "")[-12000:],
                              max_tokens=4000, stage="video_review", episode_id=ep, scene_no=cut.get("scene_no"), cut_code=cut.get("code"), note="검사원(형식 정리)")
        rv = pick_json(text)
    insp = {"findings": [f for f in (rv.get("findings") or []) if isinstance(f, dict)][:20], "summary": rv.get("summary") or ""}
    # 감독 최종 판정(대표 결정 2026-11-30): 연출 의도를 아는 감독이 검사 사실과 장면을 씬 비전에 대조해 통과·다시 만들기를 정하고, 고칠 방법도 직접 정한다
    plan = {}
    try:
        plan = next((x.get("plan") or {} for x in rpc("agent_scene_plans", p_token=TOKEN, p_episode=ep) or [] if inum(x.get("scene_no") or 0) == inum(cut.get("scene_no") or 0)), {}) or {}
    except Exception:
        pass
    dmodel = setting(ctx, "generation", "claude_judge", "claude-sonnet-5-5")   # 비용(12/1): 판정은 Sonnet 기본(설정에서 Opus로 바꿀 수 있음)
    dcontent = [x for i, x in enumerate(content) if x.get("type") != "image" or (i // 2) % 2 == 0][:40]   # 장면은 1초 간격만(비용)
    dcontent.append({"type": "text", "text": "[이 쇼트의 제작 지시서]\n" + json.dumps(cut.get("shot_sheet") or {}, ensure_ascii=False)[:5000]
                     + "\n[씬 연출 계획]\n" + json.dumps(plan, ensure_ascii=False)[:3000]
                     + "\n[검사원이 본 사실]\n" + json.dumps(insp, ensure_ascii=False)[:5000]})
    dsys = director_system(ctx) + """

[이번 일: 생성된 영상의 감독 최종 판정 — 감독이 끝까지 책임진다]
장면(1초 간격)과 검사원이 본 사실을 이 쇼트의 목적·씬 비전과 대조해 정한다. 기준은 'EP02·참고 유튜브 같은 드라마 화면으로 그대로 쓸 수 있는가'.
- pass: 시청자가 이질감·결함을 느끼지 않고, 이 쇼트의 연출 목적(시선·동작·구도·무빙·감정)이 산다. 결함이 일부 구간뿐이고 편집으로 그 구간을 빼고 써도 목적이 살면 pass + edit_note(쓸 구간 '0.4~3.2초').
- remake: 치명 결함(사람·팔·손 개수, 같은 쪽 손 둘, 소품 중복, 다른 얼굴, 얼굴이 화면 가장자리에 잘림, 배경음악, 대사 다름)이 쓸 구간에 있거나, 연출 목적이 살지 않음(밋밋함·시선 틀림·감정 없음).
- remake면 fix에 다음 테이크를 어떻게 바꿀지 감독이 직접 쓴다: 연출 의도는 지키고 결함의 원인을 없앤다. 얼굴을 자르거나 동작·감정을 지워 결함을 피하지 않는다.
  (예: 손 좌우 결함 → 손 하나만 움직이게, 카메라 위치·손등/손바닥·엄지 방향 명시 / 얼굴 노출 → 역광 실루엣·초점 밖으로)
- 속도(대표 지시 12/1): 지시에 없는 슬로 모션·늘어진 동작은 결함. 1초 간격 장면에서 한 동작(마이크 들기·손 잡기 등)이 2초 넘게 이어지면 느린 것.
  편집에서 빠르게(1.25~2배) 하면 자연스러워지면 pass + edit_note에 '속도 1.5배'처럼 적고, 대사 입 모양이 있어 빠르게 할 수 없으면 remake(fix: 실제 속도, 1초 안에 끝내고 반응으로 채우기).
- 판정은 '시청자가 이상하다고 느끼는가'로 본다(대표 지적 12/2). 머리 가르마·팔찌 재질·셔츠 색조·0.5초 타이밍 차이 같은 세부는 그것만으로 remake하지 않는다.
- quality: 0~100(드라마 화면으로서의 완성도). 검사원의 가벼운 지적은 무시해도 된다.
답: <json>{"verdict": "pass|remake", "quality": 0, "why": "대표용 한두 줄(한국어)", "fix": "remake일 때 다음 테이크 지시(한국어, 구체적으로)", "edit_note": ""}</json>"""
    dec = {}
    try:
        dtext, dcost = claude(dmodel, dsys, dcontent, max_tokens=16000, stage="video_review", episode_id=ep,
                              scene_no=cut.get("scene_no"), cut_code=cut.get("code"), note="감독 최종 판정")
        dec = pick_json(dtext) or {}
    except Exception as ex:
        log(f"감독 판정 실패 → 검사 결과로 판정: {ex}")
    crit = [f for f in insp["findings"] if f.get("severity") == "치명"]
    if dec.get("verdict") not in ("pass", "remake"):
        dec = {"verdict": "remake" if crit else "pass", "quality": None, "why": insp["summary"], "fix": "; ".join(f.get("what", "") for f in crit)[:600]}
    rv["inspection"] = insp
    rv["director"] = dec
    rv["verdict"] = "pass" if dec["verdict"] == "pass" else "fail"
    rv["summary"] = (dec.get("why") or insp["summary"] or "")[:400]
    rv["fix_for_director"] = dec.get("fix") or ""
    rv["issues"] = [{"t": f.get("t"), "problem": f"[{f.get('severity')}] {f.get('what')}", "fix": ""} for f in insp["findings"]][:12]
    if sound:
        rv["sound"] = {"heard_text": sound["heard_text"], "curve": sound["curve"]}
    sc = {k: num(v) for k, v in (rv.get("scores") or {}).items()}
    if not sound:   # 소리 분석이 없으면 소리 두 항목은 점수에서 뺀다(0점이 섞여 멀쩡한 컷이 불합격·유료 재생성되던 문제)
        sc.pop("voice_emotion", None); sc.pop("voice_consistency", None)
    got = {k: w for k, w in WEIGHTS.items() if sc.get(k) is not None}
    score = round(sum(sc[k] * w for k, w in got.items()) / (sum(got.values()) or 1), 1)
    if num(dec.get("quality")) is not None:   # 점수는 감독이 본 드라마 화면 완성도
        score = round(float(num(dec.get("quality"))), 1)
    passed = rv.get("verdict") == "pass"   # 판정은 감독(검사원 점수로 떨어뜨리지 않음)
    verdict = "pass" if passed else "fail"
    rv["score"] = score
    rpc("agent_save_take", p_token=TOKEN, p={"id": take_id, "review": rv, "score": score, "verdict": verdict})
    rpc("agent_update_cut", p_token=TOKEN, p_id=cut["id"], p={"status": "passed" if passed else "failed", **({"best_take_id": take_id} if passed else {})})
    set_cost_outcome([take.get("cost_event_id"), rcost], "success" if passed else "failed",
                     None if passed else (rv.get("summary") or "영상 감수 불합격")[:300], None if passed else "director")
    if not passed:
        for l in rv.get("lessons") or []:
            try:
                rpc("agent_add_lesson", p_token=TOKEN, p_lesson={**l, "series_id": (take.get("episode") or {}).get("series_id"),
                                                                 "sources": ["영상감수자"], "cut_refs": [cut.get("code")]})
            except Exception as ex:
                log(f"교훈 기록 실패: {ex}")
    folder = ((take.get("files") or {}).get(PLATFORM) or {}).get("folder")
    if folder and os.path.isdir(folder):
        try:
            write_scene_info(folder, {**take, "verdict": verdict, "score": score}, {})
        except Exception:
            pass
    notify(f"{cut['code']} {'통과' if passed else '불합격'} ({score}점)", (rv.get("summary") or "")[:300], "info" if passed else "warning")
    try:
        if passed:
            auto_rough_cut(ep)
        else:
            maybe_auto_retry(ctx, ep, cut, take, rv)
    except Exception as ex:
        log(f"감수 뒤 이어 하기 실패: {ex}")
    return verdict, score


def maybe_auto_retry(ctx, ep, cut, take, rv):
    """설정 '자동 재시도 횟수' 안이면 감독이 감수 의견으로 고치고 → 사진·목소리 준비 → 다시 생성까지 자동으로.
    마지막 재시도는 지시서의 대체 쇼트(더 단순한 앵글·반응·인서트)로. 다 써도 불합격이면 가장 점수 높은 테이크를 쓰고 대표에게 알린다(제작이 멈추지 않게)."""
    mx = int(setting(ctx, "generation", "max_auto_retries", 0) or 0)
    n = int(take.get("take_no") or 1)
    if mx <= 0:
        return
    if n > mx:
        best_of(cut, take)
        return
    why = (rv.get("fix_for_director") or rv.get("summary") or "")[:500]
    if n == mx and mx >= 2:   # 마지막 기회: 대체 쇼트
        why = ("이번이 마지막 재시도다. 이 쇼트의 연출 목적(sheet.purpose·씬 비전)은 지키면서 AI가 망가뜨리기 쉬운 요소만 더 단순하게 바꾼다: "
               "손은 하나만 움직이고, 화면 속 인물 1명, 카메라 고정 또는 아주 느린 무빙 하나, 동작 하나. 얼굴을 자르거나 감정·시선을 지우지 않는다. "
               "대사·쇼트 길이·쇼트의 역할은 그대로. 감독 판정: " + why)[:800]
    rpc("agent_update_cut", p_token=TOKEN, p_id=cut["id"], p={"fix_request": f"[자동 재시도 {n}/{mx}] " + why})
    rpc("agent_add_task", p_token=TOKEN, p={"kind": "director", "episode_id": ep, "scene_no": cut.get("scene_no"), "cut_id": cut["id"],
                                           "payload": {"cut_id": cut["id"], "auto_retry": True}})
    log(f"{cut['code']} 불합격 → 자동 재시도 {n}/{mx}")


def best_of(cut, take):
    """자동 재시도를 다 써도 불합격: 점수가 가장 높은 테이크를 이 쇼트에 쓰고(편집이 멈추지 않게) 대표에게 알린다."""
    c = rpc("agent_get_cut", p_token=TOKEN, p_id=cut["id"]) or {}
    tks = [x for x in (c.get("takes") or []) if x.get("status") == "completed"] or [take]
    b = max(tks, key=lambda x: num(x.get("score")) or 0)
    rpc("agent_update_cut", p_token=TOKEN, p_id=cut["id"], p={"status": "passed", "best_take_id": b["id"]})
    notify(f"{cut.get('code')} 자동 재시도를 다 썼는데도 불합격 — 가장 나은 테이크({num(b.get('score')) or 0}점)를 씀",
           "편집은 계속됩니다. 제작 탭에서 이 쇼트를 보고 보완 요청하거나 편집에서 다른 쇼트로 덮어 주세요", "warning")
    rv = b.get("review") if isinstance(b.get("review"), dict) else (take.get("review") if isinstance(take.get("review"), dict) else {})
    request_remake(cut.get("episode_id"), {**c, **cut}, "영상 감수(자동 재시도 소진)",
                   f"자동 재시도를 다 써도 불합격 — 지금은 가장 나은 테이크({num(b.get('score')) or 0}점)를 임시로 씀. {str(rv.get('summary') or '')[:300]}",
                   str(rv.get("fix_for_director") or rv.get("summary") or "")[:1200], kind="quality")
    log(f"{cut.get('code')} 재시도 소진 → 최고 점수 테이크 {b.get('take_no')}번 사용")
    try:
        auto_rough_cut(cut["episode_id"])
    except Exception as ex:
        log(f"가편집 자동 만들기 실패: {ex}")


def dlg_subs(cid, dialogue, ln):
    lines = [re.sub(r"\([^)]*\)|\[[^\]]*\]", "", re.sub(r"^\s*[^:：]{1,12}[:：]\s*", "", l)).strip() for l in str(dialogue or "").split("\n")]
    lines = [l for l in lines if l]
    span = max(0.6, (ln - 0.3) / max(1, len(lines)))
    return [{"id": f"s{uuid.uuid4().hex[:6]}", "clip_id": cid, "rs": round(0.15 + k * span, 3), "re": round(min(ln, 0.15 + (k + 1) * span - 0.05), 3), "text": text}
            for k, text in enumerate(lines)]


def shot_build(cuts, take_of):
    """쇼트 방식 타임라인: 주 화면은 순서대로(clips, 그 소리가 계속 흐름), 덮는 쇼트는 위층(covers, 화면만 잠깐),
    내레이션은 따로 만든 목소리(vo). take_of(cut) → (take_id, 길이초) 또는 None."""
    order = sorted(cuts, key=lambda x: (inum(x.get("scene_no") or 0), inum(x.get("cut_no") or 0)))
    clips, covers, vo, subs, by_code, seq, pool = [], [], [], [], {}, [], []
    for c in order:
        sh = shot_of(c) or {}
        if sh.get("role") == "cover":
            seq.append(("cover", c, sh))
            continue
        tk = take_of(c)
        if not tk:
            continue
        tid, ln = tk
        cid = f"c{uuid.uuid4().hex[:6]}"
        # ⑧ 리듬: 첫 0.3초(사진에서 막 움직이기 시작하는 정지 구간)는 자르고, 대사 없는 동작·넓은 화면은 화면에 4.5초까지만
        t_in = 0.3 if ln > 3 else 0
        talk = bool((c.get("dialogue") or "").strip()) or bool(sh.get("narration"))
        t_out = ln if talk else min(ln, t_in + 4.5)
        clip = {"id": cid, "cut_id": c["id"], "take_id": tid, "in": t_in, "out": t_out, "src_len": ln, "gap": 0, "voice_offset": 0, "voice_gain": 1}
        clips.append(clip)
        by_code[c.get("code")] = (clip, c)
        seq.append(("main", c, clip))
        subs += dlg_subs(cid, c.get("dialogue"), t_out - t_in)
        for nl in sh.get("narration") or []:
            if not nl.get("path"):
                continue
            at, nlen = max(0.0, float(nl.get("at") or 0.5)), float(nl.get("seconds") or 0) or max(1.0, len(nl.get("text") or "") / 6)
            vo.append({"id": f"v{uuid.uuid4().hex[:6]}", "clip_id": cid, "at": round(at, 2), "len": round(nlen, 2), "path": nl["path"],
                       "text": nl.get("text") or "", "speaker": nl.get("speaker") or "", "gain": 1})
            subs.append({"id": f"s{uuid.uuid4().hex[:6]}", "clip_id": cid, "rs": round(at, 3), "re": round(at + nlen, 3), "text": nl.get("text") or ""})
    last = None
    for kind, c, x in seq:
        if kind == "main":
            last = (x, c)
            continue
        tk = take_of(c)
        if tk:
            pool.append({"code": c.get("code"), "cut_id": c["id"], "take_id": tk[0], "in": 0.3, "src_len": float(tk[1]), "kind": x.get("kind") or ""})
        tgt = by_code.get(x.get("over")) or (last if last and inum(last[1].get("scene_no") or 0) == inum(c.get("scene_no") or 0) else None)
        if not tk or not tgt:
            continue
        clip = tgt[0]
        dur = float(clip["out"]) - float(clip["in"])
        at = min(max(0.3, float(x.get("at") or 1.0)), max(0.3, dur - 1.0))
        ln = min(float(x.get("len") or 2.0), dur - at - 0.2, float(tk[1]) - 0.4)
        if ln < 0.8:
            continue
        covers.append({"id": f"o{uuid.uuid4().hex[:6]}", "cut_id": c["id"], "take_id": tk[0], "clip_id": clip["id"], "at": round(at, 2), "len": round(ln, 2),
                       "in": 0.3, "src_len": float(tk[1]), "kind": x.get("kind") or ""})
        pool[-1]["used"] = True
    # ⑧ 리듬: 덮기 없이 5초 넘게 한 쇼트에 머무는 말하기 화면이 있으면, 같은 씬에서 아직 안 쓴 반응·손 쇼트로 가운데를 덮는다
    used_at = {}
    for o in covers:
        used_at.setdefault(o["clip_id"], []).append((o["at"], o["at"] + o["len"]))
    scene_of = {x["id"]: inum(c.get("scene_no") or 0) for _, c, x in seq if _ == "main"}
    for clip in clips:
        dur = float(clip["out"]) - float(clip["in"])
        spans = sorted(used_at.get(clip["id"], []))
        longest, prev = 0.0, 0.0
        for a, b in spans + [(dur, dur)]:
            longest, prev = max(longest, a - prev), max(prev, b)
        if dur < 5.0 or longest <= 4.5:
            continue
        sc = scene_of.get(clip["id"])
        spare = next((pl for pl in pool if not pl.get("used") and inum((next((c for _, c, _x in seq if c["id"] == pl["cut_id"]), {}) or {}).get("scene_no") or 0) == sc), None)
        if not spare:
            continue
        at = round(max(1.0, dur / 2 - 1.0), 2)
        ln2 = round(min(2.0, dur - at - 0.3, spare["src_len"] - 0.4), 2)
        if ln2 < 1.0 or any(not (at + ln2 <= a or at >= b) for a, b in spans):
            continue
        spare["used"] = True
        covers.append({"id": f"o{uuid.uuid4().hex[:6]}", "cut_id": spare["cut_id"], "take_id": spare["take_id"], "clip_id": clip["id"], "at": at, "len": ln2,
                       "in": 0.3, "src_len": spare["src_len"], "kind": spare.get("kind") or "", "auto": True})
    for pl in pool:
        pl.pop("used", None)
    return {"clips": clips, "covers": covers, "vo": vo, "subs": subs, "cover_pool": pool}


def auto_rough_cut(ep):
    """한 화의 모든 컷이 통과하면 기본 타임라인(통과 영상 순서대로 + 대사 자막)으로 가편집 미리보기를 자동으로 만든다.
    대표가 이미 편집을 시작한 화는 건드리지 않는다(DB가 확인)."""
    cuts = rpc("agent_list_cuts", p_token=TOKEN, p_episode=ep, p_scene=None) or []
    live = [c for c in cuts if c.get("status") != "hold"]
    if not live or any(not c.get("best_take_id") for c in live):
        return
    def take_of(c):
        tk = rpc("agent_get_take", p_token=TOKEN, p_id=c["best_take_id"]) or {}
        return c["best_take_id"], float(tk.get("seconds") or c.get("seconds") or 5)
    if any(shot_of(c) for c in live):   # 쇼트 방식: 주 화면 + 덮는 쇼트(위층) + 내레이션
        b = shot_build(live, take_of)
        clips, subs, extra = b["clips"], b["subs"], {"covers": b["covers"], "vo": b["vo"], "cover_pool": b["cover_pool"]}
    else:
        clips, subs, extra = [], [], {}
        for c in sorted(live, key=lambda x: (inum(x.get("scene_no") or 0), inum(x.get("cut_no") or 0))):
            tid, ln = take_of(c)
            cid = f"c{uuid.uuid4().hex[:6]}"
            clips.append({"id": cid, "cut_id": c["id"], "take_id": tid, "in": 0, "out": ln, "src_len": ln, "gap": 0, "voice_offset": 0, "voice_gain": 1})
            subs += dlg_subs(cid, c.get("dialogue"), ln)
    rid = rpc("agent_rough_cut", p_token=TOKEN, p_episode=ep, p_timeline={"clips": clips, "music": [], "subs": subs, "settings": {}, **extra})
    if rid:
        notify("가편집본 자동 생성", f"모든 컷({len(clips)}개)이 감수를 통과해 가편집 미리보기를 만들고 있습니다. 편집 탭에서 다듬고 완성본을 내보내 주세요")


@task("video_review")
def t_video_review(t):
    mode = (t.get("payload") or {}).get("mode")
    if mode in FOCUS:   # 대표가 컷에서 누른 영상·음성·감정 감수(컷 상태는 바꾸지 않음)
        return review_take_focus(t["take_id"], mode)
    try:
        v, s = review_take(t["take_id"])
    except Exception as e:
        if (t.get("attempts") or 1) >= 2 and not is_transient(str(e)):   # 마지막 시도: 컷을 '감수 중'에 묶어 두지 않는다
            try:
                tk = rpc("agent_get_take", p_token=TOKEN, p_id=t["take_id"]) or {}
                if (tk.get("cut") or {}).get("status") == "reviewing":
                    rpc("agent_update_cut", p_token=TOKEN, p_id=tk["cut"]["id"], p={"status": "failed"})
            except Exception:
                pass
        raise
    return f"감수 {v} ({s}점)"


@task("store")
def t_store(t):
    """집 윈도우: 원본을 받아 씬 폴더(OneDrive)에 원본·영상(무음)·대사·현장음으로 나눠 보관."""
    take = rpc("agent_get_take", p_token=TOKEN, p_id=t["take_id"])
    if not take:
        raise RuntimeError("테이크를 찾지 못했습니다")
    tmp = os.path.join(HOME, "work", f"{take['id']}.mp4")
    ok = False
    if take.get("remote_url"):
        try:
            fetch_to(take["remote_url"], tmp)
            ok = True
        except Exception as ex:
            log(f"Higgsfield 원본 받기 실패, 미리보기로 대신: {ex}")
    if not ok and (take.get("files") or {}).get("preview"):
        fetch_to(storage_signed_url("takes", take["files"]["preview"], 900), tmp)
        ok = True
    if not ok:
        raise RuntimeError("받을 영상이 없습니다(원본 주소 만료, 미리보기 없음)")
    files = save_local_package(take, tmp)
    rpc("agent_save_take", p_token=TOKEN, p={"id": take["id"], "files": {PLATFORM: files}})
    try:
        os.remove(tmp)
    except OSError:
        pass
    return f"보관 완료: {files['folder']}"


# ---------------- ElevenLabs: 목소리 디자인
def el_key():
    k = (secrets("elevenlabs_api_key").get("elevenlabs_api_key") or "").strip().strip('"\'')
    if not k:
        raise RuntimeError("ElevenLabs 키가 없습니다. 대시보드 설정 → API 키에서 넣어 주세요")
    return k


def el_json(path, body=None, method="POST", timeout=180):
    code, data = http_json("https://api.elevenlabs.io" + path, {"xi-api-key": el_key(), "Content-Type": "application/json",
                                                                 "Accept": "application/json"}, method, body, timeout=timeout)
    if code not in (200, 201):
        det = (data or {}).get("detail") if isinstance(data, dict) else data
        msg = (det.get("message") or det.get("status")) if isinstance(det, dict) else det
        raise RuntimeError(f"ElevenLabs {code}: {str(msg)[:300]}")
    return data


# ---------------- 바이블 사진 디자인: Soul 2(실사 인물) + Soul ID(얼굴 고정)
PHOTO_LOOK = ("Photorealistic photograph of a real person, shot on a full-frame camera with an 85mm lens, clean clear healthy skin with an even tone and light natural makeup like a Korean drama actor, "
              "no blemishes, spots, acne, moles or oily shine, still real skin and not plastic, soft flattering light, realistic hair strands, no makeup filter, no illustration, no 3D render, "
              "no text, no letters, no captions, no name tags, no subtitles, no watermark, no logo.")
SET_SHOTS = [("정면 얼굴", "Head-and-shoulders portrait facing the camera, neutral expression, plain light grey studio background."),
             ("3/4 얼굴", "Three-quarter view portrait turned slightly to the left, gentle smile, plain light grey studio background."),
             ("전신·의상", "Full-body shot standing naturally, wearing the signature outfit, plain light grey studio background."),
             ("감정 표정", "Close-up portrait with a strong emotional expression matching the character, plain light grey studio background.")]


GPT_SHEET = ("Character reference sheet for a live-action Korean TV drama: ONE real person shown in THREE side-by-side panels on a plain light grey studio background - "
             "left: full body from the front wearing the outfit described; middle: full body from the back in the same outfit; right: head-and-shoulders face close-up facing the camera, neutral expression. "
             "The same person, face, hairstyle, body shape and outfit in all three panels. Photorealistic, clean, clear, healthy skin with an even tone like a well-groomed Korean drama actor (light natural makeup; no blemishes, spots, acne, moles or oily shine; still real skin, not plastic), true-to-life colors, soft even studio light. "
             "Modest clothing fully covering the body. No text, no labels, no logos, no borders between panels.")


def oa_key():
    k = (secrets("openai_api_key").get("openai_api_key") or "").strip().strip('"\'')
    if not k:
        raise RuntimeError("OpenAI API 키가 없습니다. 대시보드 설정 → API 키에서 넣어 주세요")
    return k


def gpt_image(prompt, refs=None, size="1536x1024", quality="high", model=None, note="GPT Image 인물 시트"):
    """GPT Image(OpenAI)로 사진 한 장 → 이 컴퓨터의 PNG 경로. refs(주소·파일 경로)가 있으면 그 사진의 사람을 그대로 이어 그린다(edits)."""
    model = model or "gpt-image-2.6-sunburst"   # GPT Image 2.6 기본 모델(빠른 것은 -flare)
    key = oa_key()
    out = os.path.join(HOME, "work", f"gpt_{uuid.uuid4().hex[:8]}.png")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    local_refs = []
    for i, r in enumerate((refs or [])[:8]):
        if r.startswith("http"):
            lp = os.path.join(HOME, "work", f"gref_{uuid.uuid4().hex[:6]}_{i}.img")
            fetch_to(r, lp)
            png = lp + ".png"
            ff("-i", lp, png)
            local_refs.append(png)
        else:
            local_refs.append(r)
    def call(m, mod=True):
        if local_refs:
            boundary = "----nyx" + uuid.uuid4().hex
            part = lambda k, v: f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
            body = part("model", m) + part("prompt", prompt) + part("size", size) + part("quality", quality) + part("n", "1") + (part("moderation", "low") if mod else b"")
            for j, lp in enumerate(local_refs):
                with open(lp, "rb") as f:
                    body += (f'--{boundary}\r\nContent-Disposition: form-data; name="image[]"; filename="ref{j}.png"\r\nContent-Type: image/png\r\n\r\n').encode() + f.read() + b"\r\n"
            body += f"--{boundary}--\r\n".encode()
            req = urllib.request.Request("https://api.openai.com/v1/images/edits", data=body, method="POST",
                                         headers={"Authorization": f"Bearer {key}", "Content-Type": f"multipart/form-data; boundary={boundary}"})
        else:
            req = urllib.request.Request("https://api.openai.com/v1/images/generations", method="POST",
                                         data=json.dumps({"model": m, "prompt": prompt, "size": size, "quality": quality, "n": 1, **({"moderation": "low"} if mod else {})}).encode(),
                                         headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=600) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            raw = e.read()[:400].decode("utf-8", "replace")
            raise RuntimeError(f"GPT Image {e.code}: {raw}") from None
    try:
        mod = True
        for _ in range(3):
            try:
                d = call(model, mod)
                break
            except RuntimeError as ex:
                msg = str(ex).lower()
                if "moderation" in msg and mod:   # 이 모델이 moderation 칸을 받지 않으면 빼고
                    mod = False
                elif "model" in msg and model != "gpt-image-2":   # 모델 이름이 없으면 한 단계 앞 모델로
                    model = "gpt-image-2"
                else:
                    raise
        else:
            raise RuntimeError("GPT Image 요청이 계속 거절됐습니다")
        b64 = ((d.get("data") or [{}])[0] or {}).get("b64_json")
        if not b64:
            raise RuntimeError("GPT Image 결과에 사진이 없습니다")
        with open(out, "wb") as f:
            f.write(base64.b64decode(b64))
        u = d.get("usage") or {}
        log_cost("image", "openai", model, {"input_tokens": u.get("input_tokens"), "output_tokens": u.get("output_tokens"), "images": 1, "size": size, "quality": quality},
                 outcome="success", note=note)
        return out
    finally:
        for lp in local_refs:
            if "gref_" in lp:
                for x in (lp, lp[:-4] if lp.endswith(".png") else lp):
                    try:
                        os.remove(x)
                    except OSError:
                        pass


CORE_CACHE = {}


def core_identity(prompt_en, name):
    """원래 인물 묘사에서 살·머리·화장·옷이 바뀌어도 변하지 않는 코어 특징만 뽑는다(영어 1~3문장)."""
    if not prompt_en:
        return ""
    key = hashlib.sha1(prompt_en.encode()).hexdigest()
    if key in CORE_CACHE:
        return CORE_CACHE[key]
    try:
        txt, _ = claude("claude-haiku-5-5", "From a character description, extract ONLY permanent identity features that do not change with weight gain/loss, hairstyle, makeup, outfit or age stage: "
                        "ethnicity, bone structure, eye shape and color, eyebrow shape, nose, lip shape, ears, hairline, skin tone, height (clean clear skin: do not describe moles, spots or blemishes). "
                        "English, 1-3 sentences, no names. Answer <json>{\"core\": \"\"}</json>", prompt_en[:2500], max_tokens=400, stage="other", note=f"코어 특징: {name}")
        m = re.search(r"\{.*\}", txt or "", re.S)
        core = (json.loads(m.group(0)).get("core") or "").strip() if m else ""
    except Exception as ex:
        log(f"{name}: 코어 특징 뽑기 실패: {ex}")
        core = ""
    CORE_CACHE[key] = core[:600]
    return CORE_CACHE[key]


def cast_continue(d, why=""):
    """GPT 인물 자동생성 사슬: 이 인물이 끝나면(성공·실패 모두) 다음 인물로."""
    if d.get("cast_since") and d.get("series_id"):
        try:
            rpc("agent_add_task", p_token=TOKEN, p={"kind": "gpt_cast", "payload": {"series_id": d["series_id"], "since": d["cast_since"], "after": why[:80],
                                                                       **({"cats": d["cast_cats"]} if d.get("cast_cats") else {})}})
        except Exception as ex:
            log(f"인물 자동생성 다음 순서 맡기기 실패: {ex}")


def cast_stale_sweep():
    """자동생성 사슬 지키기(대표 요청 12/20): 후보가 10분 넘게 '선택 대기'면 추천 사진으로 등록하고 다음 사람으로 넘어간다."""
    try:
        rows = rpc("agent_cast_stale", p_token=TOKEN, p_minutes=10) or []
    except Exception as ex:
        log(f"멈춘 자동생성 확인 실패: {ex}")
        return
    for row in rows:
        try:
            d = rpc("agent_get_photo_design", p_token=TOKEN, p_id=row["id"])
            if not d or d.get("status") != "ready":
                continue
            rv = d.get("review") or {}
            prev = d.get("previews") or []
            items = [x for x in (rv.get("items") or []) if x.get("path")] or [{"path": x.get("path"), "ok": True} for x in prev]
            if not any(x.get("ok") for x in items):   # 확인에서 걸렸어도 시간이 지나면 1번 후보를 추천으로(대표가 나중에 손봄)
                items = [{**x, "ok": True} for x in items]
            best = [n for n in (rv.get("best") or []) if isinstance(n, int)] or [1]
            msg = photo_auto_continue(d, items, best)
            log(f"{d.get('entry_name')}: 후보가 10분 넘게 대기 → 추천 사진으로 등록하고 다음으로 ({msg})")
            notify(f"{d.get('entry_name')} 후보를 추천 사진으로 등록했습니다",
                   "10분 넘게 선택 대기로 남아 자동생성이 멈추지 않게 추천 사진으로 넣고 다음 사람으로 넘어갔습니다. 마음에 안 들면 바이블에서 다시 만들어 주세요")
        except Exception as ex:
            log(f"멈춘 후보 자동 등록 실패: {ex}")


@task("gpt_cast")
def t_gpt_cast(t):
    """바이블 인물을 GPT 3칸 시트로 1명씩 자동생성: 원래 인물(코어) 먼저 → 그 사람의 단계를 순서대로(앞에서 적용된 같은 사람 사진을 참고)."""
    p = t.get("payload") or {}
    cats = p.get("cats") or None   # 바이블 분류별 버튼(인물·소품·장소/배경). 없으면 모두
    r = (rpc("agent_gpt_cast_next", p_token=TOKEN, p_series=p["series_id"], p_since=p["since"], p_cats=cats) if cats
         else rpc("agent_gpt_cast_next", p_token=TOKEN, p_series=p["series_id"], p_since=p["since"])) or {}
    what = "·".join(dict.fromkeys({"character": "인물", "prop": "소품", "location": "장소/배경", "background": "장소/배경"}.get(c, c) for c in cats)) if cats else "인물·소품·장소/배경"
    if r.get("busy"):
        return "지금 만드는 인물이 끝나면 다음으로 넘어갑니다"
    if r.get("done"):
        left = r.get("left") or 0
        notify(f"GPT {what} 자동생성 완료" if not left else f"GPT {what} 자동생성 끝 — {left}개는 사진이 없습니다",
               "바이블 탭에서 확인해 주세요. 마음에 안 드는 것은 한 줄 보완 후 다시 만들 수 있습니다" if not left else "실패했거나 원래 인물이 없어 건너뛴 항목입니다. 바이블 탭에서 확인해 주세요",
               "info" if not left else "warning")
        return f"{what} 자동생성 끝(사진 없는 항목 {left}개)"
    if r.get("category") and r["category"] != "character":
        return f"{r.get('name')} {'소품' if r['category'] == 'prop' else '장소'} 사진(GPT) 만들기 시작"
    return f"{r.get('name')} {'코어(원래 인물)' if r.get('root') else '단계'} 시트 만들기 시작"


def upload_local_image(local, path):
    jpg = local + ".jpg"
    ff("-i", local, "-q:v", "2", jpg)
    p = storage_upload(path, jpg, "image/jpeg")
    for x in (local, jpg):
        try:
            os.remove(x)
        except OSError:
            pass
    return p


def upload_from_url(url, path):
    if url.startswith("local:"):   # GPT Image가 만든 이 컴퓨터의 파일
        return upload_local_image(url[6:], path)
    local = os.path.join(HOME, "work", f"ph_{uuid.uuid4().hex[:8]}.img")
    fetch_to(url, local)
    jpg = local + ".jpg"
    ff("-i", local, "-q:v", "2", jpg)
    p = storage_upload(path, jpg, "image/jpeg")
    for x in (local, jpg):
        try:
            os.remove(x)
        except OSError:
            pass
    return p


def _photo_generate(d, name):
    """사진 디자인 한 번 만들기 → (사진 주소들, 모델)."""
    cm = (d.get("model") or (d.get("generation") or {}).get("char_photo_model") or "seedream")
    kin_refs, kin_note = [], ""
    fresh = bool(d.get("fresh"))   # 고쳐쓰기 뒤 새로 만들기: 예전 사진(이 인물·다른 단계)을 참고로 넣지 않는다. 단계는 코어 사진만
    if fresh and d["category"] == "character":
        root_k = next((k for k in (d.get("kin") or []) if k.get("root")), None)
        d = {**d, "kin": [root_k] if (root_k and d.get("same_as")) else []}
    if d["category"] == "character" and d.get("kin"):
        # 같은 사람(원래 인물·다른 모습 단계)의 적용된 사진을 참고로: 단계가 바뀌어도 한눈에 같은 사람으로 보이게
        for k in d["kin"]:
            for pth in (k.get("images") or [])[:2]:
                if len(kin_refs) >= (6 if cm == "gpt" else 4):
                    break
                try:
                    kin_refs.append(storage_signed_url("bible", pth, 7200))
                except Exception as ex:
                    log(f"{name}: 같은 사람 참고 사진 주소 실패: {ex}")
        if kin_refs:
            who = ", ".join(f"{k.get('name')}" for k in d["kin"][:4])
            kin_note = (" The reference photos show the SAME PERSON at other stages of the story (" + who + "). "
                        "Keep her/his identity clearly recognizable: same ethnicity, age, eye shape and eye color, skin tone, ears, hairline, distinctive marks and the same signature accessories. "
                        "Change only what this description states (body shape, face changes after surgery, hair, makeup, outfit). Do not copy the reference outfits or backgrounds.")
            progress(f"{name}: 같은 사람 사진 {len(kin_refs)}장을 참고로 얼굴이 이어지게 만드는 중")
    if d["category"] == "character" and cm == "gpt":   # 대표 결정(12/3): 인물 얼굴·체형은 GPT Image 3칸 시트 1장(정면 전신·뒷모습·얼굴)
        model = "gpt-image-2.6-sunburst"
        is_root = not d.get("same_as")
        own = []
        for pth in ([] if fresh else (d.get("images") or [])[:2]):
            try:
                own.append(storage_signed_url("bible", pth, 7200))
            except Exception as ex:
                log(f"{name}: 지금 바이블 사진 주소 실패: {ex}")
        refs = (own + [u for u in kin_refs if u not in own])[:8]
        if fresh:
            log(f"{name}: 고쳐 쓴 묘사로 새로 만듭니다 — 예전 사진은 참고로 넣지 않음" + (" (코어 사진만 참고)" if refs else ""))
        outfit = "" if d.get("no_details") else (d.get("details") or "").strip()   # 기준 사진만 화별 의상·소품 메모 없이(12/20)
        text = GPT_SHEET + " PERSON: " + d["prompt"] + (" OUTFIT/DETAILS: " + outfit[:600] if outfit else "")
        if is_root:   # 원래 인물 = 코어: 살이 찌고 변해도 같은 사람으로 보이게 하는 기준
            text += (" This sheet is the CORE IDENTITY ANCHOR of this character for the whole series: make the permanent features "
                     "(bone structure, eye shape and color, eyebrows, nose, lips, ears, hairline, skin tone) distinct, clear and memorable, with clean clear skin (no moles or spots), "
                     "so the same person stays recognizable later even after gaining or losing weight, changing hair, makeup or style.")
        else:
            root = next((k for k in (d.get("kin") or []) if k.get("root")), None)
            core = core_identity(root.get("prompt_en") or "", root.get("name") or "") if root else ""
            text += (f" STAGE: this is the same person as the core character ({root.get('name') if root else 'reference'}) at another stage of the story"
                     + (f" ({d.get('stage')})" if d.get("stage") else "") + "."
                     + (f" CORE IDENTITY (never changes): {core}" if core else "")
                     + " The first reference photo is the core identity sheet: keep that person's face structure, eyes, nose, lips, ears, skin tone identical (clean clear skin). "
                       "Change ONLY what this stage describes (body weight and shape, face fullness, hair, makeup, outfit, age signs)."
                     + (" Other reference photos show the same person at earlier stages, in story order." if len(refs) > 1 else ""))
        if own:
            text += f" Reference photos 1-{len(own)} are this stage's previously approved look; keep them."
        if re.search(r"beauty mark|\bmole\b|freckle", d["prompt"] or "", re.I):   # 묘사에 적힌 점은 '점 없는 깨끗한 피부' 규칙보다 우선(12/20 서윤)
            text += " EXCEPTION: keep the beauty mark / mole exactly as described in PERSON - it is a defining feature of this character."
        progress(f"{name} GPT로 인물 3칸 시트 1장을 만드는 중 ({'코어(원래 인물)' if is_root else '단계 · 코어 사진 참고'} · 참고 사진 {len(refs)}장)")
        return ["local:" + gpt_image(text, refs, "1536x1024")], model
    if d["category"] != "character" and (d.get("model") or "gpt") == "gpt":   # 대표 결정(12/15): 소품·장소·배경도 GPT 이미지 1장
        own = []
        for pth in (d.get("images") or [])[:2]:
            try:
                own.append(storage_signed_url("bible", pth, 7200))
            except Exception as ex:
                log(f"{name}: 지금 바이블 사진 주소 실패: {ex}")
        look = {"prop": ("Photorealistic product reference photograph of this single object for a live-action Korean drama: the object alone, centered, whole object visible, "
                         "true-to-life materials, wear and scale, soft even studio light, plain neutral light-grey background, no people, no hands, no text, no logos, no watermark."),
                "background": ("Photorealistic wide background plate for a live-action Korean drama, real cinema camera, natural light and atmosphere, "
                               "empty of people, no text, no signs with readable letters, no watermark.")}.get(
            d["category"], "Photorealistic establishing photograph of this location for a live-action Korean drama, real cinema camera, natural light, wide view that shows the space clearly, empty of people, no readable text, no watermark.")
        det = (d.get("details") or "").strip()
        text = look + " SUBJECT: " + d["prompt"] + (" DETAILS: " + det[:500] if det else "") + (" Keep the look of the reference photos." if own else "")
        progress(f"{name} GPT로 {'소품' if d['category'] == 'prop' else '장소'} 기준 사진 1장을 만드는 중")
        return ["local:" + gpt_image(text, own, "1024x1024" if d["category"] == "prop" else "1536x1024",
                                     note=f"GPT Image {'소품' if d['category'] == 'prop' else '장소'} 사진 · {name}")], "gpt-image-2.6-sunburst"
    if d["category"] == "character" and cm == "soul2" and not kin_refs:
        progress(f"{name} 실사 인물 사진 후보를 만드는 중 (Soul 2)")
        urls = soul_images(d["prompt"] + " " + PHOTO_LOOK, n=4, aspect="3:4")
        model = SOUL2
    elif d["category"] == "character":   # 다른 모델(나노바나나 프로·Grok)로 후보 4장을 동시에 — 고른 사진으로 얼굴 학습(Soul ID)은 그대로
        model = char_photo_model("seedream" if cm == "soul2" else cm)   # Soul 2는 참고 사진을 못 받아, 같은 사람 사진이 있으면 참고 사진을 받는 모델로
        progress(f"{name} 실사 인물 사진 후보 4장을 동시에 만드는 중 ({model_label(model)})")
        res = parallel([(lambda: hf_image(d["prompt"] + kin_note + " Head-and-shoulders portrait, plain light grey background. " + PHOTO_LOOK, kin_refs, "3:4", model)) for _ in range(4)], workers=4)
        urls = [u for u in res if isinstance(u, str) and u]
        if not urls:
            raise RuntimeError(f"인물 사진 후보 실패({model}): {res[0]}")
    else:
        model = resolve_image_model(d.get("generation") or {})
        progress(f"{name} 사진 후보를 만드는 중")
        urls = []
        for _ in range(2):
            look = {"prop": " Photorealistic product photograph of the object alone, true-to-life materials and scale, soft studio light, plain neutral background, no people, no text.",
                    "background": " Photorealistic wide background plate photograph, real camera, natural light and atmosphere, no people, no text."}.get(
                d["category"], " Photorealistic location photograph, natural light, no people, no text.")
            st = hf_submit_wait(model, {"prompt": d["prompt"] + look, "aspect_ratio": "9:16"}, "사진")
            urls += find_image_urls(st.get("images") or st)[:1]
    return urls, model


@task("photo_design")
def t_photo_design(t):
    did = (t.get("payload") or {}).get("design_id")
    d = rpc("agent_get_photo_design", p_token=TOKEN, p_id=did)
    if not d:
        raise RuntimeError("사진 디자인 요청을 찾지 못했습니다")
    name = d["entry_name"]
    # 순서: 그 항목의 영어 프롬프트 반영·코디네이터 감수가 진행 중이면 그게 끝난 뒤에 만든다
    if d.get("prompt_pending") and waited(t) < 180:   # 최대 약 3분만 기다리고, 그 뒤엔 지금 프롬프트로 만든다
        rpc("agent_update_photo_design", p_token=TOKEN, p_id=did, p={"status": "queued"})
        raise Retry(20, "바이블 영어 프롬프트 반영이 끝나길 기다리는 중(최대 3분, 끝나면 바로 만듭니다)")
    if d.get("use_bible") and d.get("prompt_en"):   # 대표가 묘사 칸을 손대지 않았으면 만들 때의 최신 영어 프롬프트
        d["prompt"] = d["prompt_en"]
    lr = d.get("last_review") or {}   # 지난 후보에서 코디네이터가 찾은 문제를 이번 프롬프트에 반영
    if d.get("use_bible") and lr.get("prompt_improved") and not lr.get("bible_fixed"):
        d["prompt"] = lr["prompt_improved"]
    if lr.get("avoid"):
        d["prompt"] = (d.get("prompt") or "").rstrip(". ") + ". Avoid: " + ", ".join(lr["avoid"]) + "."
    if re.search(r"[가-힣]", d.get("prompt") or ""):
        # 한글 묘사는 작가실이 영어 프롬프트로 옮긴 뒤에 만든다(사진 모델은 영어가 정확)
        if d.get("prompt_en"):
            d["prompt"] = d["prompt_en"]
        else:   # 기다리지 않고 바로 영어로 옮긴다(몇 초)
            progress(f"{name}: 한글 묘사를 영어 프롬프트로 바로 옮기는 중")
            txt, _ = claude("claude-sonnet-5-5", "드라마 인물·장소 사진 생성용 영어 프롬프트로 옮긴다. 눈에 보이는 특징만, 4~6문장, 이름·브랜드·한글 금지. 답은 <json>{\"prompt_en\": \"\"}</json>",
                            d.get("prompt") or "", max_tokens=1200, stage="other", note=f"사진용 영어 프롬프트: {name}")
            en = clean_en(txt)
            if en:
                d["prompt"] = en
    REJECT = re.compile(r"nsfw|safety|moderation|content.?filter|inappropriate|prohibited|sensitive", re.I)   # 403(키·권한 문제)은 내용 거절이 아니라 다시 써도 소용없음
    def gen_once():
        return _photo_generate(d, name)
    try:
        try:
            urls, model = gen_once()
        except Exception as ex1:
            if not REJECT.search(str(ex1)) or d.get("_safe_done"):
                raise
            progress(f"{name}: 생성 서비스가 내용을 거절해 코디네이터가 표현을 완곡하게 고쳐 다시 만드는 중")
            fixed, changed = safe_prompt(d["prompt"], name)
            if not fixed:
                raise
            d["prompt"], d["_safe_done"] = fixed, True
            rpc("agent_update_photo_design", p_token=TOKEN, p_id=did, p={"review": {"items": [], "summary": f"내용 거절 → 코디네이터가 표현을 완곡하게 고쳐 다시 만듦: {changed}",
                                                                                 "prompt_improved": fixed, "improve_note": changed}})
            urls, model = gen_once()
        # 동시에 올리고, 하나가 실패해도 나머지 후보는 살린다(이미 결제된 사진을 통째로 버리고 다시 사던 문제)
        ups = parallel([(lambda i=i, u=u: upload_from_url(u, f"photos/{did}/{i}_{uuid.uuid4().hex[:6]}.jpg")) for i, u in enumerate(urls, 1)], workers=4)
        for r in ups:
            if isinstance(r, Exception):
                log(f"{name}: 후보 1장 올리기 실패: {r}")
        previews = [{"path": r} for r in ups if r and not isinstance(r, Exception)]
    except Exception as e:
        if is_transient(str(e)) and (t.get("attempts") or 1) < 3:
            raise
        rpc("agent_update_photo_design", p_token=TOKEN, p_id=did, p={"status": "failed", "error": str(e)[:500]})
        notify(f"{name} 사진을 만들지 못했습니다", str(e)[:200], "warning")
        cast_continue(d, "실패")
        raise
    if not previews:
        rpc("agent_update_photo_design", p_token=TOKEN, p_id=did, p={"status": "failed", "error": "후보가 만들어지지 않았습니다"})
        raise RuntimeError("후보가 만들어지지 않았습니다")
    rpc("agent_update_photo_design", p_token=TOKEN, p_id=did, p={"status": "ready", "previews": previews})
    rpc("agent_add_task", p_token=TOKEN, p={"kind": "coord_review", "payload": {"design_id": did, "entry_id": d.get("entry_id"), "series_id": d.get("series_id")}})
    notify(f"{name} 사진 후보 {len(previews)}장 도착", "코디네이터가 확인해 추천 사진으로 바이블까지 자동 반영합니다" if d.get("auto_apply") else "바이블 탭에서 마음에 드는 사진을 골라 주세요")
    return f"{name} 사진 후보 {len(previews)}장"


@task("photo_set")
def t_photo_set(t):
    """고른 사진으로 Soul ID 학습 → 같은 얼굴로 기준 사진 세트."""
    did = (t.get("payload") or {}).get("design_id")
    d = rpc("agent_get_photo_design", p_token=TOKEN, p_id=did)
    if not d:
        raise RuntimeError("사진 디자인 요청을 찾지 못했습니다")
    name = d["entry_name"]
    try:
        chosen = d.get("chosen") or []
        src = [storage_signed_url(x.get("bucket") or "takes", x["path"], 7200) for x in chosen if x.get("path")]
        if not src:
            raise RuntimeError("고른 사진이 없습니다")
        cm = d.get("model") or (d.get("generation") or {}).get("char_photo_model") or "seedream"
        if cm == "gpt":   # GPT 시트: 고른 시트 자체가 기준(정면·뒷모습·얼굴이 다 들어 있음) + 같은 얼굴로 얼굴 클로즈업·3/4 두 장을 더
            progress(f"{name} 고른 GPT 시트로 얼굴 기준 사진을 더 만드는 중")
            ref_set = [{"label": "3칸 시트", "path": chosen[0]["path"], "bucket": chosen[0].get("bucket") or "takes"}]
            look = (d.get("prompt_en") or d.get("description") or d.get("prompt") or "")[:900]
            extra = [("정면 얼굴", "Head-and-shoulders portrait facing the camera, neutral expression, plain light grey studio background."),
                     ("3/4 얼굴", "Three-quarter view portrait turned slightly to the left, plain light grey studio background.")]
            res = parallel([(lambda lb=lb, sh=sh: {"label": lb, "path": upload_local_image(gpt_image(
                f"The SAME person as in the reference character sheet - copy the face, hairstyle, body shape and outfit exactly. {sh} Photorealistic, clean, clear, healthy skin with an even tone like a well-groomed Korean drama actor (light natural makeup; no blemishes, spots, acne, moles or oily shine; still real skin, not plastic). {look}",
                src[:1], "1024x1536"), f"photos/{did}/set_{lb}_{uuid.uuid4().hex[:6]}.jpg")}) for lb, sh in extra], workers=2)
            ref_set += [r for r in res if not isinstance(r, Exception)]
            rpc("agent_update_photo_design", p_token=TOKEN, p_id=did, p={"status": "set_ready", "soul_id": "gpt-sheet", "ref_set": ref_set})
            rpc("agent_add_task", p_token=TOKEN, p={"kind": "coord_review", "payload": {"design_id": did, "entry_id": d.get("entry_id"), "series_id": d.get("series_id")}})
            notify(f"{name} GPT 인물 시트 고정 완료", f"시트 + 얼굴 사진 {len(ref_set) - 1}장 — 바이블 탭에서 확인하고 적용해 주세요")
            return f"{name} GPT 시트 + 얼굴 {len(ref_set) - 1}장"
        use_nano = cm != "soul2"   # soul2가 아니면 얼굴 학습 없이 고른 사진을 참고 사진으로(Seedream 5.0 Pro·나노바나나 프로 등)
        if use_nano:   # 나노바나나 프로: 얼굴 학습 없이, 고른 사진을 참고 사진으로 같은 얼굴의 기준 사진을 바로 만든다(빠름)
            soul_id = "nano-ref"
            nmodel = char_photo_model(cm)
        elif d.get("soul_id") and d.get("soul_id") != "nano-ref":   # 다시 시도: 이미 끝난 얼굴 학습은 다시 사지 않는다
            soul_id = d["soul_id"]
            progress(f"{name} 이미 학습한 얼굴(Soul ID)로 기준 사진을 이어서 만듭니다")
        else:
            progress(f"{name} 얼굴 학습 중 (Soul ID, 수 분 걸림)")
            soul_id = soul_train(f"{d.get('series_title') or 'NYX'} · {name}", src)
        rpc("agent_update_photo_design", p_token=TOKEN, p_id=did, p={"status": "training", "soul_id": soul_id})
        look = (d.get("prompt_en") or d.get("description") or d.get("prompt") or "")[:900]   # 사진 모델에는 영어 프롬프트
        outfit = (d.get("details") or "")[:500]
        progress(f"{name} 기준 사진 {len(SET_SHOTS)}장을 동시에 만드는 중")

        def shot_fn(i, label, shot):
            text = f"{look} {outfit if label == '전신·의상' else ''} {shot} {PHOTO_LOOK}"
            if use_nano:
                gen = lambda: hf_image(text + " Keep exactly the same person (face, age, body proportions) as in the reference photos.", src[:4], "3:4", nmodel)
            else:
                gen = lambda: soul_images(text, n=1, aspect="3:4", soul_id=soul_id)[0]
            return lambda: {"label": label, "path": upload_from_url(gen(), f"photos/{did}/set_{i + 1}_{uuid.uuid4().hex[:6]}.jpg")}
        res = parallel([shot_fn(i, lb, sh) for i, (lb, sh) in enumerate(SET_SHOTS)], workers=len(SET_SHOTS))
        ref_set = []
        for (label, _), r in zip(SET_SHOTS, res):
            if isinstance(r, Exception):
                log(f"기준 사진 실패({label}): {r}")
            else:
                ref_set.append(r)
        if not ref_set:
            raise RuntimeError("기준 사진이 하나도 만들어지지 않았습니다: " + str(next((r for r in res if isinstance(r, Exception)), ""))[:200])
    except Exception as e:
        rpc("agent_update_photo_design", p_token=TOKEN, p_id=did, p={"status": "failed", "error": str(e)[:500]})
        raise
    rpc("agent_update_photo_design", p_token=TOKEN, p_id=did, p={"status": "set_ready", "soul_id": soul_id, "ref_set": ref_set})
    rpc("agent_add_task", p_token=TOKEN, p={"kind": "coord_review", "payload": {"design_id": did, "entry_id": d.get("entry_id"), "series_id": d.get("series_id")}})
    notify(f"{name} 얼굴 고정 완료", f"기준 사진 {len(ref_set)}장 — " + ("코디네이터 확인 뒤 바이블에 자동 반영합니다" if d.get("auto_apply") else "바이블 탭에서 확인하고 적용해 주세요"))
    return f"{name} {'나노바나나 프로 참고 사진 고정' if use_nano else 'Soul ID'} + 기준 사진 {len(ref_set)}장"


@task("voice_design")
def t_voice_design(t):
    """목소리 후보 만들기. 어디서 실패해도 디자인이 '만드는 중'에 남지 않게(그러면 시리즈 목소리 설계가 그 인물을 영영 건너뜀)."""
    try:
        return _voice_design(t)
    except Exception as e:
        if not (is_transient(str(e)) and (t.get("attempts") or 1) < 4):
            try:
                rpc("agent_update_voice_design", p_token=TOKEN, p_id=(t.get("payload") or {}).get("design_id"), p={"status": "failed", "error": str(e)[:500]})
            except Exception:
                pass
        raise


def _voice_design(t):
    did = (t.get("payload") or {}).get("design_id")
    d = rpc("agent_get_voice_design", p_token=TOKEN, p_id=did)
    if not d:
        raise RuntimeError("목소리 디자인 요청을 찾지 못했습니다")
    if d.get("sample_path"):
        return _voice_clone(d)
    progress(f"{d['entry_name']} 목소리 후보를 만드는 중")
    if len((d.get("sample_text") or "").strip()) < 100:   # 들어 볼 대사는 코디네이터가 대본에서 뽑아 쓴다
        d["sample_text"] = voice_sample_text(d)
    body = {"voice_description": voice_desc(d["description"])}
    sample = (d.get("sample_text") or "").strip()
    if len(sample) >= 100:
        body["text"] = sample[:1000]
    else:
        body["auto_generate_text"] = True
    try:
        data = el_json("/v1/text-to-voice/design", body, timeout=300)
    except Exception as e:
        rpc("agent_update_voice_design", p_token=TOKEN, p_id=did, p={"status": "failed", "error": str(e)[:500]})
        raise
    previews = []
    for i, p in enumerate(data.get("previews") or [], 1):
        ext = "mp3" if "mpeg" in (p.get("media_type") or "audio/mpeg") else "wav"
        local = os.path.join(HOME, "work", f"vd_{did}_{i}.{ext}")
        os.makedirs(os.path.dirname(local), exist_ok=True)
        with open(local, "wb") as f:
            f.write(base64.b64decode(p.get("audio_base_64") or ""))
        path = storage_upload(f"voices/{did}/{i}_{uuid.uuid4().hex[:6]}.{ext}", local, p.get("media_type") or "audio/mpeg")
        os.remove(local)
        previews.append({"generated_voice_id": p.get("generated_voice_id"), "path": path, "duration": p.get("duration_secs")})
    if not previews:
        rpc("agent_update_voice_design", p_token=TOKEN, p_id=did, p={"status": "failed", "error": "후보가 만들어지지 않았습니다"})
        raise RuntimeError("후보가 만들어지지 않았습니다")
    rpc("agent_update_voice_design", p_token=TOKEN, p_id=did, p={"status": "ready", "previews": previews})
    log_cost("audio", "elevenlabs", "voice-design", {"calls": 1}, note=f"목소리 디자인: {d['entry_name']}", outcome="success")
    if d.get("auto"):   # 사진처럼: 대표가 고르기 전에 추천 후보(1번)를 먼저 바이블에 넣어 둔다 → 대사 미리 듣기가 바로 이 목소리로 나온다
        d = dict(d, previews=previews, chosen_generated_id=previews[0]["generated_voice_id"])
        rpc("agent_update_voice_design", p_token=TOKEN, p_id=did, p={"status": "saving", "chosen_generated_id": d["chosen_generated_id"]})
        vid = _voice_save_design(d)
        r = rpc("agent_voice_link", p_token=TOKEN, p_design=did, p_force=bool(d.get("force_apply")))
        notify(f"{d['entry_name']} 추천 목소리 적용", f"후보 {len(previews)}개 중 1번을 먼저 넣었습니다({'바이블 적용' if r == 'linked' else '대표가 정한 목소리는 그대로 둠'}). 바이블 → 목소리에서 다른 후보로 바꿀 수 있습니다")
        return f"{d['entry_name']} 추천 목소리 적용 ({vid})"
    notify(f"{d['entry_name']} 목소리 후보 {len(previews)}개 도착", "바이블 탭에서 들어 보고 골라 주세요")
    return f"{d['entry_name']} 후보 {len(previews)}개"


# 대표 지시(기본 목소리): 모든 인물은 젊고, 사람 같은(AI 티 없는), 나긋하고 부드러운 목소리가 기본. 그 위에 인물마다 감정선만 얹는다.
VOICE_BASE = ("Young adult voice in their early-to-mid 20s, light and youthful timbre, soft and gentle, warm and calm, "
              "natural conversational Korean delivery like a real person talking, relaxed breathing, subtle natural pauses, "
              "human sentence endings: the last syllable softly trails off with a natural Korean falling intonation (gentle rise only for questions), "
              "a little breath or softness at the end, never clipped, abrupt, flat or sing-song robotic endings, "
              "not deep, not husky, not raspy, not mature, not middle-aged, not an announcer or narrator, not robotic or synthetic, "
              "clean close-mic studio recording.")
_OLD_WORDS = re.compile(r"\b(deep(er|ly)?|husky|raspy|gravell?y|gruff|mature|middle[- ]aged|elderly|old(er)?|aged|baritone|bass|booming|"
                        r"authoritative|commanding|heavy|weathered|30s|40s|50s|60s|thirties|forties|fifties|sixties|announcer|narrator)\b[,]?", re.I)


def voice_desc(desc):
    """목소리 설명 → 기본 목소리(젊고 나긋·사람 같음)를 앞에 두고, 나이 들게 만드는 낱말은 뺀 뒤 인물별 감정선을 붙인다."""
    body = re.sub(r"\b(in\s+)?(his|her|their)\s+(early|mid|late)?[- ]?(\d0s|thirties|forties|fifties|sixties)\b|\b(aged|age)\s*\d+\b|\d{2}\s*(대|세)", "",
                  (desc or "").split("\n[노래]")[0], flags=re.I)
    body = _OLD_WORDS.sub("", body)
    body = re.sub(r"\s{2,}", " ", re.sub(r"\s+,", ",", body)).strip(" ,.")
    return (VOICE_BASE + (" Character and emotional color: " + body if body else ""))[:1000]


def voice_sample_text(d):
    """코디네이터: 목소리 후보를 들어 볼 한국어 대사 120~250자. 대본에 이 인물 대사가 있으면 그 대사를 이어 붙여 쓰고,
    적으면 인물 설정·감정선에 맞춘 자기소개로 쓴다(감정이 두세 번 바뀌게 → 목소리 폭을 들을 수 있게)."""
    name = re.sub(r"\s*\(.*?\)\s*", "", d.get("entry_name") or "").strip()
    lines = []
    try:
        cast = rpc("agent_series_cast", p_token=TOKEN, p_series=d.get("series_id")) or {}
        for s in cast.get("scripts") or []:
            for ln in (s.get("text") or "").splitlines():
                m = re.match(r"\s*([^:：]{1,15})[:：]\s*(.+)", ln)
                if m and re.sub(r"\s*\(.*?\)\s*", "", m.group(1)).strip() == name:
                    lines.append(m.group(2).strip())
    except Exception as ex:
        log(f"대본에서 대사 찾기 실패: {ex}")
    try:
        text, _ = claude("claude-sonnet-5-5", """너는 코디네이터다. ElevenLabs 목소리 후보를 들어 볼 한국어 대사를 쓴다.
- 대본 대사가 있으면 그 대사들을 인용해 자연스럽게 이어 붙인다(괄호 지문은 빼고). 모자라면 인물 말투로 한두 문장 보탠다.
- 대사가 거의 없으면 인물 설정과 감정선에 맞춘 자기소개를 쓴다.
- 120~250자, 감정이 두세 번 바뀌게(예: 설렘 → 긴장 → 다짐). 대사 문장만, 따옴표·설명·이름표 없이.
답: <json>{"text": ""}</json>""", json.dumps({"인물": d.get("entry_name"), "요약": d.get("entry_summary"), "설정": (d.get("entry_description") or "")[:800],
                         "목소리 설명": (d.get("description") or "")[:500], "대본 대사": lines[:40]}, ensure_ascii=False),
            max_tokens=800, stage="other", note=f"목소리 시험 대사: {d.get('entry_name')}")
        t = (safe_json(text).get("text") or "").strip()
        if len(t) >= 80:
            return t[:400]
    except Exception as ex:
        log(f"시험 대사 쓰기 실패: {ex}")
    base = " ".join(lines)[:250]
    return base if len(base) >= 100 else (base + f" 안녕하세요, 저는 {name}이에요. 오늘은 정말 떨리지만, 여기까지 온 이유를 잊지 않을 거예요. 끝까지 해낼게요.")[:300]


def _voice_clone(d):
    """대표가 올린 목소리 파일 → ElevenLabs 즉시 복제(IVC) → 시험 대사로 미리 듣기 → 바이블에 적용."""
    did = d["id"]
    progress(f"{d['entry_name']} 올린 목소리 파일로 ElevenLabs 목소리를 만드는 중")
    ext = (d["sample_path"].rsplit(".", 1)[-1] or "mp3").lower()[:5]
    local = os.path.join(HOME, "work", f"vc_{did}.{ext}")
    fetch_to(storage_signed_url("takes", d["sample_path"], 600), local)
    with open(local, "rb") as f:
        data = f.read()
    os.remove(local)
    boundary = "----nyx" + uuid.uuid4().hex
    field = lambda k, v: f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
    ctype = {"mp3": "audio/mpeg", "wav": "audio/wav", "m4a": "audio/mp4", "ogg": "audio/ogg", "webm": "audio/webm"}.get(ext, "application/octet-stream")
    body = field("name", f"{d['entry_name']} · {d.get('series_title') or 'NYX'}"[:100]) + field("remove_background_noise", "true") \
        + field("description", (d.get("description") or "")[:500]) \
        + f'--{boundary}\r\nContent-Disposition: form-data; name="files"; filename="sample.{ext}"\r\nContent-Type: {ctype}\r\n\r\n'.encode() + data + f"\r\n--{boundary}--\r\n".encode()
    req = urllib.request.Request("https://api.elevenlabs.io/v1/voices/add", data=body, method="POST",
                                 headers={"xi-api-key": el_key(), "Content-Type": f"multipart/form-data; boundary={boundary}"})
    try:
        with urllib.request.urlopen(req, timeout=300) as r:
            vid = json.loads(r.read()).get("voice_id")
    except urllib.error.HTTPError as e:
        msg = e.read()[:300].decode("utf-8", "replace")
        hint = " (ElevenLabs 요금제에서 목소리 복제가 막혀 있거나, 파일이 너무 짧거나(30초 이상 권장) 형식이 맞지 않을 수 있습니다)"
        rpc("agent_update_voice_design", p_token=TOKEN, p_id=did, p={"status": "failed", "error": f"ElevenLabs {e.code}: {msg}{hint}"[:500]})
        raise RuntimeError(f"ElevenLabs 목소리 복제 실패 {e.code}: {msg}{hint}") from None
    if not vid:
        rpc("agent_update_voice_design", p_token=TOKEN, p_id=did, p={"status": "failed", "error": "ElevenLabs가 목소리 ID를 주지 않았습니다"})
        raise RuntimeError("ElevenLabs가 목소리 ID를 주지 않았습니다")
    upd = {"status": "saved", "voice_id": vid}
    try:   # 저장한 목소리로 시험 대사를 읽혀 바로 들어 볼 수 있게
        audio = tts_line(vid, (d.get("sample_text") or "안녕하세요. 오늘부터 이 목소리로 연기합니다.")[:400], "", "eleven_v3")
        lp = os.path.join(HOME, "work", f"vcp_{did}.mp3")
        with open(lp, "wb") as f:
            f.write(audio)
        upd["preview_path"] = storage_upload(f"voices/{did}/clone_{uuid.uuid4().hex[:6]}.mp3", lp, "audio/mpeg")
        os.remove(lp)
    except Exception as ex:
        log(f"복제 목소리 미리 듣기 실패: {ex}")
    rpc("agent_update_voice_design", p_token=TOKEN, p_id=did, p=upd)
    rpc("agent_voice_link", p_token=TOKEN, p_design=did)
    log_cost("audio", "elevenlabs", "voice-clone", {"calls": 1}, note=f"목소리 복제: {d['entry_name']}", outcome="success")
    notify(f"{d['entry_name']} 목소리 반영", "올린 목소리 파일로 만든 목소리를 바이블에 넣었습니다. 대사 미리 듣기가 이 목소리로 바뀝니다")
    return f"{d['entry_name']} 올린 목소리 반영 ({vid})"


@task("bible_extract")
def t_bible_extract(t):
    """작가실: 대본을 화별로 읽어 씬마다 필요한 인물·장소·소품을 뽑아 바이블에 올린다(새 항목은 대표 적용 대기 수정안)."""
    p = t.get("payload") or {}
    sid = t.get("series_id") or p.get("series_id")
    ov = rpc("agent_bible_overview", p_token=TOKEN, p_series=sid, p_episode=t.get("episode_id") or p.get("episode_id")) or {}
    title = (ov.get("series") or {}).get("title", "")
    known = [{k: e.get(k) for k in ("category", "name", "summary", "same_as", "stage") if e.get(k)} for e in ov.get("entries") or []]
    # 대본 파일 앞부분에서 가져온 작품 공통 설정(캐릭터 정의·외형 단계·공통 규칙) — 인물 묘사의 1차 근거
    common = "\n\n".join(f"[{e.get('name')}]\n{e.get('description')}" for e in ov.get("entries") or []
                         if e.get("category") == "style" and (e.get("description") or "").strip())[:12000]
    eps = [e for e in ov.get("episodes") or [] if (e.get("text") or "").strip()]
    if p.get("episode_numbers"):   # 12/24 수정본 올리기: 바뀐 화만 다시 읽어 새로 생긴 인물·장소·소품을 찾는다
        want = {int(x) for x in p["episode_numbers"]}
        eps = [e for e in eps if int(e.get("number") or 0) in want]
    if not eps:
        if p.get("then_cast"):
            notify("인물을 찾을 대본이 없습니다", "대본 탭에서 1화 대본을 먼저 넣은 뒤 GPT 인물 자동생성을 다시 눌러 주세요", "warning")
        return "읽을 대본이 없습니다"
    system = """너는 드라마 작가실의 미술·캐스팅 담당이다. 대본을 읽고 씬마다 화면에 나와야 하는 것을 빠짐없이 뽑아 시리즈 바이블 항목으로 만든다.
- category: character(대사가 있거나 얼굴이 보이는 인물. 단역도 얼굴이 나오면 포함, '군중'처럼 얼굴이 중요하지 않으면 제외),
  location(씬이 벌어지는 장소. 같은 장소는 하나로), background(장소와 별도로 화면 뒤에 보이는 배경: 창밖 풍경, 도시 야경, 하늘, 무대 뒤 스크린 등. 반복되거나 분위기에 중요한 것만),
  prop(줄거리·연속성에 중요한 물건: 반복 등장, 클로즈업, 인물의 상징).
- 이미 바이블에 있는 항목은 이름을 그대로 쓰고 appears만 채운다(description은 비워도 됨).
- 새 항목의 description: 영상·사진 모델에 그대로 넣을 영어 고정 묘사 1~3문장. 인물은 나이·국적·성별·얼굴형·머리 모양과 색·체형·분위기,
  장소는 공간 구조·재질·색·시간대·빛, 배경은 풍경·거리감·날씨·시간대·빛, 소품은 모양·재질·색·크기. 실존 인물·배우 이름 금지.
- details: 한국어. 화별 의상·바뀌면 안 되는 특징·금지 사항.
- summary: 한국어 한 줄(대본 속 역할).
- appears: 이 항목이 나오는 씬 [{"ep": 화 번호, "scene": 씬 번호}]. 씬 번호는 대본의 씬 순서(1부터).
- 장소·소품·배경은 사진을 따로 만들지 않고 이 묘사로 바로 바이블에 적용된다. 그러니 description을 모습이 늘 같게 나올 만큼 구체적으로(구조·재질·색·크기·빛).
- 인물 모습 단계: 같은 사람의 겉모습이 달라지는 단계(작품 공통 설정의 A1·A2·B…, '1번·2번', 성형 전·후, 다이어트 전·후, 환자복·잠옷·무대복 등)는
  ① 원래 인물 항목 하나(name: "린") — description은 단계와 상관없이 늘 같은 공통 특징만(국적·나이·눈 색·목소리 느낌·늘 차는 소품 등, 의상·체형·머리는 쓰지 않음), details에 단계 목록(코드: 한 줄 요약)을 한국어로.
  ② 단계마다 항목 하나 — name은 "원래이름 단계코드"(예: "린 A1", "린 H"), "same_as": "린", "stage": "A1",
     description은 그 단계의 얼굴·체형·머리·의상까지 영상 모델에 그대로 넣을 영어 고정 묘사(공통 특징도 함께), details는 한국어로 그 단계의 의상·달라진 점,
     appears는 대본에서 그 단계로 나오는 씬(대본의 '린(A1)' 표기 기준. 표기가 없으면 사건·시간 흐름으로 판단하고 reason에 "추정: 근거"를 적는다).
  단계 코드는 작품 공통 설정에 있으면 그대로, 없으면 짧게 새로 정한다(예: "성형전", "성형후"). 작품 공통 설정에 정의됐더라도 이 화에 나오지 않는 단계는 만들지 않는다.
  겉모습이 하나뿐인 인물은 단계 없이 항목 하나만. 감정·무드(긴장, 슬픔 등)는 단계가 아니다 — 단계로 만들지 않는다.
답 형식: <json>{"items": [{"category": "", "name": "", "summary": "", "description": "", "details": "", "appears": [{"ep": 1, "scene": 1}], "same_as": "", "stage": "", "reason": ""}]}</json>
(same_as·stage는 모습 단계 항목에만. 원래 인물 항목을 단계 항목보다 먼저 적는다)"""
    total = {"new_entries": 0, "proposals": 0}
    for e in eps:
        progress(f"작가실이 {e['number']}화에서 필요한 인물·장소·소품을 찾는 중")
        user = f"시리즈: {title}\n\n" + (f"[작품 공통 설정 — 대표가 정한 캐릭터 정의·외형 단계·규칙. 인물 description·details는 이 정의를 그대로 따른다(나이·국적·외형·의상 단계 코드 포함)]\n{common}\n\n" if common else "") + f"[이미 바이블에 있는 항목]\n{json.dumps(known, ensure_ascii=False)}\n\n[{e['number']}화 {e.get('title') or ''} 대본]\n{(e.get('text') or '')[:60000]}"
        text, _ = claude("claude-opus-5-5", system, user, max_tokens=16000, stage="other", note=f"바이블 필요 항목 추출: {title} {e['number']}화")
        items = pick_json(text).get("items") or []
        for it in items:
            it["appears"] = [{"ep": inum(x.get("ep") or e["number"]), "scene": inum(x.get("scene") or 0)} for x in (it.get("appears") or []) if isinstance(x, dict)]
        r = rpc("agent_bible_upsert", p_token=TOKEN, p_series=sid, p_items=items) or {}
        for k in total:
            total[k] += int(r.get(k) or 0)
        for it in items:
            if not any(k["name"].lower() == (it.get("name") or "").lower() and k.get("category") == it.get("category") for k in known):
                known.append({k: it.get(k) for k in ("category", "name", "summary", "same_as", "stage") if it.get(k)})
    if p.get("then_cast"):
        # 대표가 'GPT 인물 자동생성 → 찾기까지 해 드릴까요? → 예'를 고른 경우: 찾은 인물을 적용하고 사진 자동생성으로 이어 간다
        n = rpc("agent_bible_apply_extracted_chars", p_token=TOKEN, p_series=sid) or 0
        rpc("agent_add_task", p_token=TOKEN, p={"kind": "gpt_cast", "payload": {"series_id": sid, "since": datetime.utcnow().isoformat() + "Z"}})
        notify(f"대본에서 찾은 인물 {n}명 적용 · 사진 만들기 시작", "원래 인물(코어)부터 1명씩 사진을 만들어 바이블에 넣습니다. 장소·소품은 묘사로 적용했습니다")
        return f"새 항목 {total['new_entries']}개 · 인물 {n}명 적용 → GPT 인물 자동생성으로 이어 감"
    if total["proposals"]:
        notify(f"바이블 필요 항목 {total['proposals']}개 제안", "바이블 탭에서 확인하고 '모두 적용 + 사진 만들기'를 눌러 주세요")
    return f"새 항목 {total['new_entries']}개 · 적용 대기 {total['proposals']}개"


def photo_block_large(path, label):
    """묘사용: 사진을 크게(긴 변 1280) 보여 준다. ffmpeg가 없으면 원본을 그대로(5MB 이하) 보낸다."""
    small = path + ".d.jpg"
    try:
        ff("-i", path, "-vf", "scale=1280:1280:force_original_aspect_ratio=decrease", "-frames:v", "1", "-q:v", "3", small)
        with open(small, "rb") as f:
            data, mt = f.read(), "image/jpeg"
        os.remove(small)
    except Exception as ex:
        log(f"사진 줄이기 실패, 원본 사용: {ex}")
        with open(path, "rb") as f:
            data = f.read()
        head = data[:12]
        mt = ("image/png" if head.startswith(b"\x89PNG") else "image/webp" if head[8:12] == b"WEBP"
              else "image/gif" if head.startswith(b"GIF") else "image/jpeg")
        if len(data) > 5_000_000:
            raise RuntimeError(f"{label}: 사진이 너무 커서 보낼 수 없습니다(5MB 이하로 줄여 주세요)")
    return [{"type": "text", "text": label},
            {"type": "image", "source": {"type": "base64", "media_type": mt, "data": base64.b64encode(data).decode()}}]


@task("photo_describe")
def t_photo_describe(t):
    """대표가 올린 외부 사진을 보고, 영상·사진 모델에 그대로 넣을 고정 묘사(영어)와 세부 사항(한국어)을 쓴다."""
    p = t.get("payload") or {}
    info = rpc("agent_bible_photo_info", p_token=TOKEN, p_version=p.get("version_id")) or {}
    if not info:
        return "대상 버전이 없습니다(삭제됨)"
    paths = (info.get("image_paths") or [])[:6]
    if not paths:
        return "사진이 없습니다"
    cat = info.get("category")
    progress(f"{info.get('name')}: 사진 {len(paths)}장 받는 중")
    blocks = []
    for i, path in enumerate(paths, 1):
        tmp = os.path.join(HOME, "work", f"desc_{uuid.uuid4().hex[:6]}.img")
        try:
            fetch_to(storage_signed_url("bible", path, 3600), tmp)
            blocks += photo_block_large(tmp, f"[사진 {i}]")
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
    focus = {
        "character": "인물: 추정 나이대, 국적·인종 인상, 성별, 얼굴형, 이마·눈썹·눈(모양·쌍꺼풀·눈꼬리)·코·입술·턱선, 피부 톤과 질감, 점·흉터 같은 특징, "
                     "머리 길이·모양·가르마·앞머리·색·질감, 키 인상·체형·어깨·자세, 표정 습관과 분위기, 사진 속 의상(종류·색·재질·핏)·액세서리·메이크업",
        "location": "장소: 실내/실외, 공간의 크기와 구조, 바닥·벽·천장 재질과 색, 가구·소품 배치, 창·문 위치, 빛의 방향·색온도·시간대, 분위기, 눈에 띄는 고유한 물건",
        "background": "배경: 무엇이 보이는 풍경인가(도시·자연·하늘·무대 등), 거리감과 원근, 주요 형태와 색, 날씨·시간대·빛의 방향과 색온도, 분위기, 눈에 띄는 고유한 요소",
        "prop": "소품: 종류, 모양과 비율, 크기(손·몸 대비), 재질과 표면 질감, 색(주색·보조색), 로고·글자·무늬(실제 상표 이름은 쓰지 말 것), 낡음·흠집, 쓰는 방식",
    }.get(cat, "사진 속 대상의 생김새를 빠짐없이")
    system = f"""너는 드라마 제작팀의 코디네이터다. 대표가 올린 기준 사진을 보고 시리즈 바이블의 고정 묘사와 영어 프롬프트를 쓴다.
이 프롬프트는 영상·사진 생성 모델에 그대로 들어가서, 모든 화에서 같은 {'얼굴' if cat == 'character' else '모습'}이 나오게 하는 기준이 된다.
다룰 것 — {focus}. 사진에 실제로 보이는 것만, 세세하고 꼼꼼하게. 여러 장이면 공통으로 일관된 특징을 쓰고 장마다 다른 것(의상·조명 등)은 details로.
실존 인물·배우·브랜드 이름, 사진 속 글자(이름표·자막·간판 글자)는 쓰지 않는다. 추측은 쓰지 않는다.
- description: 한국어. 대표가 읽고 확인할 묘사, 4~8문장. 위 항목을 빠짐없이.
- prompt_en: 영어. description과 같은 내용을 생성 모델용으로 더 구체적으로(약 80~160단어, 쉼표로 이어진 묘사 위주, 현재형). 한글 금지.
- details: 한국어. 바뀌면 안 되는 특징(얼굴·머리·체형 등), 사진별로 다른 점(의상·조명), 만들 때 주의할 점·금지 사항을 줄 단위로.
답 형식: <json>{{"description": "", "prompt_en": "", "details": ""}}</json>"""
    user = blocks + [{"type": "text", "text":
        f"시리즈: {info.get('series') or ''}\n항목: {info.get('name')} ({cat})\n대본 속 역할: {info.get('summary') or '-'}\n"
        f"지금 적혀 있는 묘사(참고만, 사진과 다르면 사진이 우선): {info.get('description') or '-'}"}]
    progress(f"{info.get('name')}: 코디네이터가 사진 {len(paths)}장을 보고 묘사·영어 프롬프트를 쓰는 중")
    text, _ = claude("claude-opus-5-5", system, user, max_tokens=4000, stage="other", note=f"코디네이터: 사진 보고 묘사·프롬프트: {info.get('name')}")
    d = safe_json(text)
    desc = (d.get("description") or "").strip()
    en = clean_en(json.dumps({"prompt_en": d.get("prompt_en") or ""}))
    if not desc:
        raise RuntimeError(f"코디네이터가 사진을 보고 묘사를 쓰지 못했습니다(답 형식 오류). 다시 시도하면 대부분 해결됩니다. 답 앞부분: {text.strip()[:120]!r}")
    rpc("agent_bible_set_description", p_token=TOKEN, p_version=info["version_id"], p_description=desc, p_details=(d.get("details") or "").strip(),
        p_reason="코디네이터가 사진을 보고 묘사·영어 프롬프트 작성")
    if en:   # 사진에서 바로 쓴 영어 프롬프트(작가실 번역보다 자세함)
        rpc("agent_bible_set_prompt", p_token=TOKEN, p_version=info["version_id"], p_prompt=en)
    rpc("agent_add_task", p_token=TOKEN, p={"kind": "coord_review", "payload": {"entry_id": info["entry_id"], "version_id": info["version_id"],
                                                                                "series_id": info.get("series_id")}})
    notify(f"{info.get('name')} 사진 보고 묘사·프롬프트 작성 완료", "코디네이터가 이어서 감수합니다. 바이블 카드의 '감수·반영 기록'에서 확인하세요")
    return f"{info.get('name')} 묘사 {len(desc)}자 · 영어 프롬프트 {len(en)}자"


@task("upscale")
def t_upscale(t):
    """편집 OK 때 '1080p로 업그레이드' → 완성본을 1080p 배포용으로 키운다(집 PC, 추가 비용 없음).
    Real-ESRGAN(realesrgan-ncnn-vulkan)이 이 컴퓨터에 있으면 AI 업스케일, 없으면 ffmpeg 고품질 확대(lanczos + 약한 선명도)."""
    p = t.get("payload") or {}
    rel = rpc("agent_get_release", p_token=TOKEN, p_id=p.get("release_id")) or {}
    rd = rel.get("render") or {}
    files = rd.get("files") or {}
    folder = files.get("folder")
    if not folder or not os.path.isdir(folder):
        raise RuntimeError(f"완성본 폴더가 이 컴퓨터에 없습니다: {folder or '(없음)'} — 완성본을 만든 컴퓨터에서 해야 합니다")
    src = next((os.path.join(folder, f) for f in sorted(os.listdir(folder)) if f.endswith(("_final.mp4", "_완성.mp4"))), None)
    if not src:
        raise RuntimeError("완성 영상(_완성.mp4)을 찾지 못했습니다")
    rpc("agent_update_release", p_token=TOKEN, p_id=rel["id"], p={"upscale_status": "running"})
    try:
        info = subprocess.run([ffmpeg(), "-hide_banner", "-i", src], capture_output=True, text=True, timeout=60).stderr
        m = re.search(r"Video:.*?, (\d{3,5})x(\d{3,5})", info)
        w, h = (int(m.group(1)), int(m.group(2))) if m else (0, 0)
        if not w:
            raise RuntimeError("영상 크기를 읽지 못했습니다")
        k = 1080 / min(w, h)
        W, H = int(round(w * k / 2) * 2), int(round(h * k / 2) * 2)
        if abs(w / h - 9 / 16) < 0.02:
            W, H = 1080, 1920
        elif abs(w / h - 16 / 9) < 0.02:
            W, H = 1920, 1080
        out = re.sub(r"_(final|완성)\.mp4$", r"_\1_1080p.mp4", src)
        esr = shutil.which("realesrgan-ncnn-vulkan") or next((x for x in glob.glob(os.path.join(HOME, "tools", "realesrgan*", "realesrgan-ncnn-vulkan*")) if os.access(x, os.X_OK)), None)
        method = "ffmpeg 고품질 확대"
        if esr:
            try:
                work = os.path.join(HOME, "work", f"esr_{uuid.uuid4().hex[:6]}")
                fin, fout = os.path.join(work, "in"), os.path.join(work, "out")
                os.makedirs(fin), os.makedirs(fout)
                progress(f"{rel['episode']['number']}화 AI 업스케일: 장면 나누는 중")
                ff_long("-i", src, "-qscale:v", "1", os.path.join(fin, "f%06d.jpg"))
                progress(f"{rel['episode']['number']}화 AI 업스케일 중(Real-ESRGAN, 수십 분 걸릴 수 있음)")
                # 실사 드라마라 실사용 모델(realesrgan-x4plus). 애니 모델(animevideov3)은 피부·머리카락을 그림처럼 뭉갰다. 멈춤 방지 90분 제한
                subprocess.run([esr, "-i", fin, "-o", fout, "-n", "realesrgan-x4plus", "-s", "4", "-f", "jpg"], check=True, capture_output=True, timeout=90 * 60)
                fps = re.search(r"(\d+(?:\.\d+)?) fps", info)
                ff_long("-framerate", fps.group(1) if fps else "24", "-i", os.path.join(fout, "f%06d.jpg"), "-i", src, "-map", "0:v", "-map", "1:a?",
                   "-vf", f"scale={W}:{H}:flags=lanczos", "-c:v", "libx264", "-preset", "slow", "-crf", "16", "-pix_fmt", "yuv420p",
                   "-c:a", "copy", "-movflags", "+faststart", out)
                method = "AI 업스케일(Real-ESRGAN)"
            except Exception as ex:
                log(f"AI 업스케일 실패, ffmpeg 확대로: {ex}")
                esr = None
            finally:   # 실패해도 수 GB 장면 사진을 남기지 않는다
                shutil.rmtree(work, ignore_errors=True)
        if not esr:
            progress(f"{rel['episode']['number']}화 1080p로 키우는 중(ffmpeg)")
            ff_long("-i", src, "-vf", f"scale={W}:{H}:flags=lanczos,unsharp=5:5:0.5:5:5:0.0", "-c:v", "libx264", "-preset", "slow", "-crf", "16",
               "-pix_fmt", "yuv420p", "-c:a", "copy", "-movflags", "+faststart", out)
        ff("-i", out, "-an", "-c:v", "copy", re.sub(r"_(final|완성)_1080p\.mp4$", "_video_only_1080p.mp4", out))
    except Exception as ex:
        rpc("agent_update_release", p_token=TOKEN, p_id=rel["id"], p={"upscale_status": "failed", "upscale_files": {"error": str(ex)[:300]}})
        raise
    rpc("agent_update_release", p_token=TOKEN, p_id=rel["id"], p={"upscale_status": "done", "resolution": "1080p",
                                                                  "upscale_files": {"path": out, "folder": folder, "method": method, "size": f"{W}x{H}", "platform": PLATFORM}})
    notify(f"{rel['episode']['number']}화 1080p 배포본 완성", f"{method} · {W}x{H}\n{out}")
    return f"{W}x{H} · {method}"


@task("bgm")
def t_bgm(t):
    """편집실 '이 화 음악 톤' → ElevenLabs Music으로 가사 없는 배경음악을 만들어 저장소에 올린다(편집실에서 타임라인에 넣기)."""
    p = t.get("payload") or {}
    ep = t.get("episode_id")
    prompt = (p.get("prompt") or "").strip()
    if not prompt:
        raise RuntimeError("음악 톤(프롬프트)이 비어 있습니다")
    secs = int(p.get("seconds") or 60)
    tool = p.get("tool") or "elevenlabs"
    if tool != "elevenlabs":
        raise RuntimeError(f"배경음악 도구 '{tool}'는 아직 자동 생성을 지원하지 않습니다(설정 → 제작 → 소리 도구)")
    progress(f"ElevenLabs가 배경음악 {secs}초를 만드는 중")
    data = el_music(prompt + " Instrumental only, no vocals, cinematic drama underscore that sits under dialogue.", secs, p.get("model") or "music_v2")
    local = os.path.join(HOME, "work", f"bgm_{uuid.uuid4().hex[:8]}.mp3")
    with open(local, "wb") as f:
        f.write(data)
    bgm_loud(local)
    path = storage_upload(f"music/{p.get('series_id') or 'series'}/el_{uuid.uuid4().hex[:8]}.mp3", local, "audio/mpeg")
    os.remove(local)
    log_cost("audio", "elevenlabs", "music", {"seconds": secs}, episode_id=ep, note=f"배경음악: {p.get('name') or ''}", outcome="success")
    notify("배경음악 도착", f"{p.get('name') or '이 화'} · {secs}초. 편집실 '이 화 음악 톤'에서 들어 보고 타임라인에 넣으세요")
    return json.dumps({"path": path, "seconds": secs, "name": p.get("name") or "ElevenLabs 음악"}, ensure_ascii=False)


# ------------------------------------------------------------------
# 감독 배경음악(대표 지시 12/11): 대본을 보고 씬마다 어울리고 앞뒤가 이어지며 고조되는 음악 큐를 설계 → 곡 만들기 → 타임라인 음악 줄에 씬 위치로
# ------------------------------------------------------------------
BGM_SYSTEM = """너는 한국 드라마의 음악 감독(감독과 함께 일함)이다. 작가가 준 확정 대본을 읽고 이 화의 배경음악 큐를 설계한다.
- 큐 = 같은 음악이 이어지는 씬 묶음. 감정이 바뀌는 곳에서만 큐를 나눈다(보통 한 화 3~6개). 모든 씬이 어느 큐엔가 들어간다(음악을 비울 씬은 transition "silence" 큐로 짧게).
- 연결성: 화 전체에 공통 palette(주 악기 2~3개, 조성, 기본 템포)를 정하고 모든 큐가 그 위에서 변주한다. 앞 큐의 끝과 다음 큐의 시작이 자연스럽게 이어지게
  transition을 정한다: crossfade(겹쳐 넘김, 기본), hit(감정이 확 바뀌는 순간 — 짧은 강세로 시작), silence(정적 후 시작), continue(같은 흐름을 이어 더 크게).
- 고조: intensity(1~10)로 화 전체 곡선을 그린다. 반전·클라이맥스로 갈수록 오르고, 마지막 큐는 다음 화가 궁금하게 끝난다.
- 대사 밑에 까는 음악이다: 가사·보컬 없음, 대사 주파수를 덮지 않게 중저음·여백 위주, 코미디는 가볍게(피치카토·우쿨렐레·마림바 등), 감정 장면은 피아노·현악.
- prompt_en: ElevenLabs Music용 영어 120~400자. palette를 꼭 포함하고, 이 큐의 분위기·템포(BPM)·악기·세기 변화(시작→끝)·끝맺음(페이드/이어짐)을 적는다.
  실존 곡·가수·작곡가 이름 금지. "instrumental, no vocals"를 넣는다.
- seconds: 이 큐가 덮는 씬들의 길이 합 + 3초(넘김 여유). 씬 길이를 모르면 대본 시간 표기(0:00~0:10)로 계산.
- gain: 0.25~0.45(대사 많은 큐는 낮게).
답: <json>{"palette": "영어 한 줄", "cues": [{"cue_no": 1, "scene_from": 1, "scene_to": 2, "title": "한국어 짧은 이름", "mood": "한국어: 분위기와 고조, 앞뒤 연결", "intensity": 6,
"transition": "crossfade", "prompt_en": "...", "seconds": 20, "gain": 0.35}]}</json>"""


def bgm_loud(local):
    """배경음악 음량을 방송 기준(-16 LUFS)으로 맞춘다(대표 지적 12/11: ElevenLabs 곡이 작아 대사 밑에 0.3 크기로 깔면 거의 안 들림). 실패하면 원본 그대로."""
    out = local[:-4] + "_n.mp3"
    try:
        r = subprocess.run([ffmpeg(), "-y", "-hide_banner", "-loglevel", "error", "-i", local, "-af", "loudnorm=I=-16:TP=-1.5:LRA=11",
                            "-ar", "48000", "-c:a", "libmp3lame", "-b:a", "192k", out], capture_output=True, timeout=300)
        if r.returncode == 0 and os.path.getsize(out) > 1000:
            os.replace(out, local)
    except Exception as e:
        log(f"배경음악 음량 맞추기 건너뜀: {e}")
    return local


def bgm_scene_secs(ep_id, script_text):
    """씬별 길이(초): 만든 생성이 있으면 그 길이, 없으면 대본 시간 표기."""
    secs = {}
    st = rpc("agent_auto_state", p_token=TOKEN, p_episode=ep_id) or {}
    for c in st.get("cuts") or []:
        if c.get("ms") and not c.get("auto_skip"):
            secs[int(c["scene_no"])] = secs.get(int(c["scene_no"]), 0) + float((c.get("take") or {}).get("seconds") or c.get("seconds") or 0)
    if not secs:
        for m in re.finditer(r"S#\s*(\d+)\s*\|\s*(\d+):(\d+)\s*~\s*(\d+):(\d+)", script_text or ""):
            a = int(m.group(2)) * 60 + int(m.group(3)); b = int(m.group(4)) * 60 + int(m.group(5))
            if b > a:
                secs[int(m.group(1))] = b - a
    return secs


@task("bgm_plan")
def t_bgm_plan(t):
    p = t.get("payload") or {}
    ep = t.get("episode_id")
    ctx = rpc("agent_context", p_token=TOKEN, p_episode=ep)
    sc = ctx.get("script") or {}
    text = sc.get("content") or ""
    if not text.strip():
        raise RuntimeError("확정된 대본이 없습니다 — 대본을 확정한 뒤 음악을 설계합니다")
    secs = bgm_scene_secs(ep, text)
    progress("감독이 대본을 읽고 씬별 배경음악 흐름을 설계하는 중")
    user = (f"[대표 지시 — 최우선]\n{p['hint']}\n\n" if p.get("hint") else "") \
        + "[씬 길이(초)]\n" + (json.dumps(secs, ensure_ascii=False) if secs else "(모름 — 대본 시간 표기로 계산)") + "\n\n[확정 대본]\n" + text[:60000]
    out, _ = claude("claude-opus-5-5", BGM_SYSTEM, user, max_tokens=8000, stage="director", episode_id=ep, note="감독 배경음악 설계")
    j = safe_json(out) or {}
    cues = j.get("cues") or []
    if not cues:
        raise RuntimeError(f"음악 설계 답을 형식대로 받지 못했습니다(다시 시도하면 대부분 해결): {out[:150]}")
    pal = (j.get("palette") or "").strip()
    for i, c in enumerate(cues, 1):
        c["cue_no"] = i
        c["palette"] = pal
        a, b = int(c.get("scene_from") or 1), int(c.get("scene_to") or c.get("scene_from") or 1)
        if secs:
            c["seconds"] = int(round(sum(v for k, v in secs.items() if a <= k <= b) + 3))
        c["seconds"] = max(8, min(300, int(c.get("seconds") or 30)))
        if pal and pal.lower()[:40] not in (c.get("prompt_en") or "").lower():
            c["prompt_en"] = f"{c.get('prompt_en') or ''} Shared palette for the whole episode: {pal}."
    n = rpc("agent_bgm_save_plan", p_token=TOKEN, p_episode=ep, p_version=sc.get("id"), p_cues=cues)
    if p.get("then_make", True):
        rpc("agent_add_task", p_token=TOKEN, p={"kind": "bgm_make", "episode_id": ep, "payload": {"place": bool(p.get("place"))}})
    return f"음악 큐 {n}개 설계(" + " → ".join(f"S#{c['scene_from']}~{c['scene_to']} {c.get('title') or ''}" for c in cues)[:300] + ")"


@task("bgm_make")
def t_bgm_make(t):
    p = t.get("payload") or {}
    ep = t.get("episode_id")
    if p.get("renorm"):   # 이미 만든 곡의 음량만 맞춰 새 파일로(편집실이 다음에 열 때 음악 줄 경로를 저절로 바꿈)
        n = 0
        for c in rpc("agent_bgm_cues", p_token=TOKEN, p_episode=ep) or []:
            if c.get("status") != "ready" or not c.get("path") or "_n" in c["path"].rsplit("/", 1)[-1]:
                continue
            progress(f"배경음악 큐 {c['cue_no']} 음량 맞추는 중")
            local = os.path.join(HOME, "work", f"cue_{uuid.uuid4().hex[:8]}.mp3")
            with urllib.request.urlopen(storage_signed_url("takes", c["path"]), timeout=120) as r, open(local, "wb") as f:
                f.write(r.read())
            bgm_loud(local)
            path = storage_upload(c["path"][:-4] + f"_n{uuid.uuid4().hex[:4]}.mp3", local, "audio/mpeg")
            os.remove(local)
            rpc("agent_bgm_cue_set", p_token=TOKEN, p_id=c["id"], p={"path": path})
            n += 1
        return f"배경음악 {n}곡 음량 맞춤(-16 LUFS)"
    cues = [c for c in rpc("agent_bgm_cues", p_token=TOKEN, p_episode=ep) or [] if c.get("status") in ("planned", "failed") and c.get("transition") != "skip"]
    gs = (rpc("agent_context", p_token=TOKEN, p_episode=ep) or {}).get("settings") or {}
    model = (gs.get("generation") or {}).get("music_model") or "music_v2"
    made, bad = 0, []
    for c in cues:
        progress(f"배경음악 큐 {c['cue_no']} '{c.get('title') or ''}' {c.get('seconds')}초 만드는 중")
        rpc("agent_bgm_cue_set", p_token=TOKEN, p_id=c["id"], p={"status": "making"})
        try:
            data = el_music((c.get("prompt_en") or "") + " Instrumental only, no vocals; underscore that sits under dialogue.", int(c.get("seconds") or 30), model)
            local = os.path.join(HOME, "work", f"cue_{uuid.uuid4().hex[:8]}.mp3")
            with open(local, "wb") as f:
                f.write(data)
            bgm_loud(local)
            path = storage_upload(f"music/cues/{ep}/cue{c['cue_no']}_{uuid.uuid4().hex[:6]}.mp3", local, "audio/mpeg")
            os.remove(local)
            log_cost("audio", "elevenlabs", "music", {"seconds": int(c.get("seconds") or 30)}, episode_id=ep, note=f"배경음악 큐 {c['cue_no']}: {c.get('title') or ''}", outcome="success")
            rpc("agent_bgm_cue_set", p_token=TOKEN, p_id=c["id"], p={"status": "ready", "path": path})
            made += 1
        except Exception as e:
            rpc("agent_bgm_cue_set", p_token=TOKEN, p_id=c["id"], p={"status": "failed", "error": str(e)[:400]})
            bad.append(f"큐 {c['cue_no']}: {str(e)[:120]}")
    if made:
        notify("배경음악 큐 도착", f"{made}곡 · 편집실 '🎵 감독 음악 넣기'로 씬 위치에 넣을 수 있습니다(자동 조립 때는 저절로 들어감)")
    if bad and not made:
        raise RuntimeError("배경음악을 만들지 못했습니다 — " + " / ".join(bad))
    return f"배경음악 {made}곡 만듦" + (f" · 실패 {len(bad)}곡" if bad else "")


def bgm_blocks(cues, clips, cut_scene):
    """음악 큐 → 타임라인 음악 블록. clips: [{"id","cut_id","in","out","gap"}], cut_scene: {cut_id: scene_no}. 씬 시작 위치에 맞추고 넘김 방식대로 페이드."""
    t, span = 0.0, {}
    for c in clips:
        t += max(0.0, float(c.get("gap") or 0))
        d = float(c.get("out") or 0) - float(c.get("in") or 0)
        sn = cut_scene.get(c.get("cut_id"))
        if sn is not None and d > 0.05:
            a, b = span.get(sn, (t, t))
            span[sn] = (min(a, t), max(b, t + d))
        t += max(0.0, d)
    total, out = t, []
    ready = [c for c in cues if c.get("status") == "ready" and c.get("path")]
    for i, c in enumerate(ready):
        ss = [span[s] for s in span if int(c["scene_from"]) <= s <= int(c["scene_to"])]
        if not ss:
            continue
        a, b = min(x[0] for x in ss), max(x[1] for x in ss)
        tr = (c.get("transition") or "crossfade").lower()
        nxt = (ready[i + 1].get("transition") or "crossfade").lower() if i + 1 < len(ready) else ""
        start = max(0.0, a - (1.0 if tr == "crossfade" and i else 0.0))
        src = float(c.get("seconds") or 30)
        length = min(src, max(1.0, (b - start) + (1.0 if nxt == "crossfade" else 0.3)), total - start)
        if length < 1:
            continue
        out.append({"id": "m" + uuid.uuid4().hex[:7], "path": c["path"], "name": (c.get("title") or f"큐 {c['cue_no']}")[:30], "start": round(start, 3), "in": 0,
                    "out": round(length, 3), "src_len": round(src, 3), "gain": float(c.get("gain") or 0.35),
                    "fade_in": 0.15 if tr == "hit" else 2.0 if tr == "silence" else 1.5, "fade_out": 0.4 if nxt == "hit" else 2.0, "cue_id": c["id"]})
    return out


@task("bible_suggest")
def t_bible_suggest(t):
    """작가실: 대본을 읽고 스타일·톤(전 회차 공통 화면 규칙) 또는 화별 배경음악 톤 추천안을 바이블 수정안으로 올린다."""
    p = t.get("payload") or {}
    sid = t.get("series_id") or p.get("series_id")
    what = p.get("what") or "style"
    ov = rpc("agent_bible_overview", p_token=TOKEN, p_series=sid) or {}
    title = (ov.get("series") or {}).get("title", "")
    eps = [e for e in ov.get("episodes") or [] if (e.get("text") or "").strip()]
    if not eps:
        return "읽을 대본이 없습니다"
    budget = max(6000, 200000 // max(1, len(eps)))
    scripts = "\n\n".join(f"[{x['number']}화 {x.get('title') or ''}]\n{(x.get('text') or '')[:budget]}" for x in eps)
    if what == "music":
        system = """너는 드라마 작가실의 음악 감독이다. 대본을 읽고 화별로 어울리는 배경음악 톤을 추천한다(가사 없는 연주곡, 대사 밑에 까는 음악).
- 시리즈 공통 테마 1개(name: "메인 테마", eps: []) + 화마다 1개(name: "N화 — 한 줄 요약", eps: [N]). 감정이 크게 다른 구간이 있으면 화당 2개까지.
- description: 한국어. 장르·악기·템포·분위기·세기 변화를 구체적으로(예: "저음 피아노 단음으로 시작, 느린 템포, 후반 현악이 서서히 올라오며 긴장").
- details: 한국어. 어느 씬에서 어떻게 쓰면 좋은지, 피할 것(가사, 과한 드럼 등).
답 형식: <json>{"items": [{"name": "", "description": "", "details": "", "eps": [1]}]}</json>"""
    else:
        system = """너는 드라마 작가실의 미술·촬영 감독이다. 대본을 읽고 모든 화에 공통으로 적용할 화면 스타일·톤을 추천한다.
- 1~2개 항목. 첫 항목 name: "전 회차 공통 화면 스타일". 회상·미래처럼 톤이 확 다른 시점이 대본에 있으면 두 번째 항목(예: "회상 장면 톤").
- description: 한국어. 색감·대비·조명·렌즈·심도·카메라 움직임·질감·화면 비율 느낌을 구체적으로(실사 드라마, 세로 숏폼 기준).
- details: 한국어. 금지 사항(화면 글자·워터마크·과한 필터 등)과 주의점.
답 형식: <json>{"items": [{"name": "", "description": "", "details": ""}]}</json>"""
    hint = (p.get("hint") or "").strip()
    if hint:
        system += """
[대표 제안 — 가장 먼저 반영]
대표가 원하는 방향을 적었다. 대본과 맞지 않는 부분이 있어도 대표 제안을 우선하고, 제안이 비어 있는 부분만 대본을 읽고 채운다.
제안에 나온 표현(악기·색·분위기·금지 사항)은 빠뜨리지 말고 description·details에 구체적으로 풀어 쓴다."""
    known = [e.get("name") for e in ov.get("entries") or [] if e.get("category") == ("music" if what == "music" else "style")]
    if p.get("redo") and known:
        system += f"\n이미 있는 항목 이름: {', '.join(known)}. 같은 이름을 쓰면 새 수정안으로 올라간다(대표가 비교해 고른다)."
    progress(f"작가실이 「{title}」 대본을 읽고 {'화별 배경음악 톤' if what == 'music' else '스타일·톤'}을 추천하는 중" + (" (대표 제안 반영)" if hint else ""))
    text, _ = claude("claude-opus-5-5", system, f"시리즈: {title}\n\n[대표 제안]\n{hint or '(없음 — 대본을 읽고 추천)'}\n\n[대본]\n{scripts}", max_tokens=6000, stage="other",
                     note=f"작가실 추천: {'배경음악' if what == 'music' else '스타일·톤'}")
    items = []
    for it in pick_json(text).get("items") or []:
        if not (it.get("name") and it.get("description")):
            continue
        items.append({"category": "music" if what == "music" else "style", "name": it["name"][:80], "summary": it["description"][:200],
                      "description": it["description"], "details": it.get("details") or "",
                      "appears": [{"ep": int(n), "scene": None} for n in (it.get("eps") or []) if str(n).isdigit()],
                      "reason": "작가실 추천(대표 제안 반영)" if hint else "작가실 추천(대본을 읽고)", "force_proposal": bool(p.get("redo"))})
    if not items:
        raise RuntimeError("추천안을 만들지 못했습니다")
    r = rpc("agent_bible_upsert", p_token=TOKEN, p_series=sid, p_items=items) or {}
    notify(f"작가실 {'배경음악' if what == 'music' else '스타일·톤'} 추천 {len(items)}건", "바이블 탭(또는 지시 탭 적용 대기함)에서 고쳐서 적용해 주세요")
    return f"추천 {len(items)}건 · 새 수정안 {r.get('proposals', 0)}건"


def _num_in(d, keys):
    """응답 JSON 어디에 있든 잔액처럼 보이는 숫자를 찾는다."""
    if isinstance(d, dict):
        for k, v in d.items():
            if k.lower() in keys and isinstance(v, (int, float, str)) and not isinstance(v, bool):
                try:
                    return k, float(v)
                except ValueError:
                    pass
        for v in d.values():
            r = _num_in(v, keys)
            if r:
                return r
    return None


@task("balance_check")
def t_balance_check(t):
    """비용 탭: 서비스별 남은 잔액을 API로 조회(비용 없음). 결과는 JSON으로 남겨 화면이 읽는다."""
    out = {"at": datetime.now().isoformat(timespec="seconds")}
    try:   # ElevenLabs: 구독의 남은 글자 수
        s = el_json("/v1/user/subscription", method="GET", timeout=20) or {}
        used, lim = int(s.get("character_count") or 0), int(s.get("character_limit") or 0)
        out["elevenlabs"] = {"ok": True, "tier": s.get("tier"), "used": used, "limit": lim, "left": max(0, lim - used),
                             "reset": s.get("next_character_count_reset_unix"), "status": s.get("status")}
    except Exception as ex:
        out["elevenlabs"] = {"ok": False, "error": str(ex)[:200]}
    try:   # Higgsfield: 공개 문서에 잔액 조회가 없어, 있을 법한 주소를 조회만 해 본다(없으면 '사이트에서 확인')
        h = {**hf_auth_headers(), "Accept": "application/json"}
        found = None
        for base in HF_BASES:
            for path in ("/v1/balance", "/balance", "/v1/account/balance", "/account/balance", "/v1/me", "/me", "/v1/account", "/account"):
                try:
                    code, data = http_json(base + path, h, timeout=15)
                except Exception:
                    continue
                if code == 200 and isinstance(data, dict):
                    r = _num_in(data, {"balance", "usd", "balance_usd", "credits", "credit", "remaining", "amount"})
                    if r:
                        found = {"ok": True, "field": r[0], "value": r[1], "unit": "크레딧" if "credit" in r[0].lower() else "USD", "from": base + path}
                        break
            if found:
                break
        out["higgsfield"] = found or {"ok": False, "error": "Higgsfield API가 잔액 조회를 제공하지 않습니다(사이트에서 확인)"}
    except Exception as ex:
        out["higgsfield"] = {"ok": False, "error": str(ex)[:200]}
    out["anthropic"] = {"ok": False, "error": "Anthropic은 잔액 조회 API를 제공하지 않습니다(console.anthropic.com → Billing)"}
    return json.dumps(out, ensure_ascii=False)


@task("api_check")
def t_api_check(t):
    """설정 → 실제 연결 점검: 진짜 호출을 아주 작게 한 번씩(합계 약 100~300원) 해서 경로·권한·응답 형식을 확인한다."""
    p = t.get("payload") or {}
    if p.get("probe") or p.get("get") or p.get("probe_body") or p.get("test_gen"):   # 경로·입력 칸 알아보기(빈 요청은 생성 전에 거절돼 비용 없음): 422 응답이 받는 칸을 알려 준다
        rep = []
        for path in p.get("get") or []:
            try:
                code, data = http_json(path if path.startswith("http") else f"https://api.higgsfield.ai/{path.strip('/')}", {**hf_auth_headers(), "Accept": "application/json"}, timeout=40)
                rep.append(f"GET {path} → {code}: {json.dumps(data, ensure_ascii=False)[:int(p.get('max') or 1500)]}")
            except Exception as ex:
                rep.append(f"GET {path} → 오류 {ex}")
        for path in p.get("probe") or []:
            try:
                code, data = hf_probe(path.strip("/"))
                rep.append(f"POST {path} → {code}: {json.dumps(data, ensure_ascii=False)[:int(p.get('max') or 1500)]}")
            except Exception as ex:
                rep.append(f"POST {path} → 오류 {ex}")
        for path, body in p.get("probe_body") or []:
            # 안전장치: 길이가 말이 안 되는 값(999초 등)인 요청만 보낸다 — 검사에서 늘 거절돼 생성·결제가 일어나지 않는다
            d = body.get("duration")
            if isinstance(d, (int, float)) and 0 < d <= 120:
                rep.append(f"POST {path} → 보내지 않음(길이 {d}초는 실제 생성될 수 있어 막음)")
                continue
            try:
                code, data = http_json(f"https://api.higgsfield.ai/{path.strip('/')}", {**hf_auth_headers(), "Content-Type": "application/json", "Accept": "application/json"},
                                       "POST", body, timeout=40)
                rep.append(f"POST {path} {json.dumps({k: v for k, v in body.items() if k != 'prompt'}, ensure_ascii=False)[:200]} → {code}: {json.dumps(data, ensure_ascii=False)[:int(p.get('max') or 1500)]}")
            except Exception as ex:
                rep.append(f"POST {path} → 오류 {ex}")
        tg = p.get("test_gen")
        if tg:   # 고른 모델로 아주 짧은 시험 생성 1번(실제 비용: 4초 한 번)
            vm = VIDEO_MODELS[tg["model"]]
            img = storage_signed_url("bible", tg["image_path"], 7200)
            body = {"prompt": "Image 1 = " + tg.get("what", "the object") + ".\nA slow cinematic push-in on the object from Image 1 resting on a wooden table, soft daylight, quiet room tone.",
                    "duration": int(tg.get("seconds") or 4), "resolution": tg.get("res") or vm["res"][0], "generate_audio": True, "aspect_ratio": "9:16", "image_urls": [img]}
            if tg.get("audio_path"):
                body["audio_urls"] = [storage_signed_url("takes", tg["audio_path"], 7200)]
            body = ms_adapt(vm, body)
            for k in tg.get("drop") or []:
                body.pop(k, None)
            code, data = http_json(f"https://api.higgsfield.ai/{vm['base']}/{vm['routes']['ref']}", {**hf_auth_headers(), "Content-Type": "application/json", "Accept": "application/json"},
                                   "POST", body, timeout=120)
            rep.append(f"시험 생성 {vm['name']} {json.dumps({k: v for k, v in body.items() if 'url' not in k}, ensure_ascii=False)[:300]} → {code}: {json.dumps(data, ensure_ascii=False)[:400]}")
            rid = isinstance(data, dict) and (data.get("request_id") or data.get("id"))
            if code in (200, 201, 202) and rid:
                cid = log_cost("video", "higgsfield", f"{vm['key']}-ref-{body['resolution']}", {"seconds": body["duration"]}, outcome="pending", note=f"{vm['name']} 연결 시험")
                stu = data.get("status_url") or f"https://api.higgsfield.ai/requests/{rid}/status"
                st, end = {}, time.time() + 15 * 60
                while time.time() < end:
                    time.sleep(10)
                    _, st = http_json(stu, {**hf_auth_headers(), "Accept": "application/json"}, timeout=60)
                    if (st or {}).get("status") in ("completed", "failed", "nsfw", "canceled"):
                        break
                url = (st or {}).get("status") == "completed" and find_video_url(st)
                set_cost_outcome([cid], "done" if url else "failed", "연결 시험", "tool")
                if url:
                    tmp = os.path.join(HOME, "work", f"tg_{rid[:8]}.mp4")
                    fetch_to(url, tmp)
                    path = storage_upload(f"api_check/{vm['key']}_{rid[:8]}.mp4", tmp, "video/mp4")
                    rep.append(f"완료 → takes:{path} · 길이 {media_secs(tmp)}초 · 소리 {'있음' if has_audio(tmp) else '없음'}")
                    os.remove(tmp)
                else:
                    rep.append(f"끝남: {json.dumps(st, ensure_ascii=False)[:300]}")
        return "\n".join(rep)
    out = []
    def step(name, fn):
        progress(f"점검 중: {name}")
        try:
            out.append(f"OK  {name}: {fn()}")
        except Exception as ex:
            out.append(f"실패 {name}: {str(ex)[:200]}")
    def claude_ping():
        text, _ = claude("claude-opus-5-5", "한 단어로만 답한다.", "연결 확인. '확인'이라고만 답해.", max_tokens=20, stage="other", note="실제 연결 점검")
        return text.strip()[:20]
    step("Claude", claude_ping)
    def nano():
        try:
            os.remove(os.path.join(HOME, "hf_models.json"))
        except OSError:
            pass
        NANO_STATE.update(ok=None, at=0.0)
        m = resolve_image_model({})
        return f"{model_label(m)} ({m})" + ("" if m == NANO_PRO else f" — 나노바나나 프로는 지금 쓸 수 없음: {NANO_STATE['why']}")
    step("장면 사진 모델 경로", nano)
    def soul():
        u = soul_images("A Korean woman in her 20s, plain grey background, natural light. " + PHOTO_LOOK, n=1, aspect="3:4")[0]
        path = upload_from_url(u, f"api_check/{uuid.uuid4().hex[:8]}.jpg")
        return f"사진 1장 받음 → {path}"
    step("Soul 2 실사 인물 사진", soul)
    def scene():
        m = resolve_image_model({})
        st = hf_submit_wait(m, {"prompt": "A small cozy cafe interior, natural light, photorealistic, no people, no text.", "aspect_ratio": "9:16"}, "점검 사진")
        urls = find_image_urls(st.get("images") or st)
        if not urls:
            raise RuntimeError(f"사진 주소 없음: {str(st)[:150]}")
        return f"{m} 사진 1장 받음"
    step("장면 사진 생성", scene)
    vid = p.get("voice_id")
    if vid:
        mp3 = os.path.join(HOME, "work", "check_tts.mp3")
        def tts():
            data = tts_line(vid, "연결 확인입니다. 잘 들리나요?", "[excited]", "eleven_v3")
            with open(mp3, "wb") as f:
                f.write(data)
            return f"{len(data) // 1024}KB 음성 받음"
        step("ElevenLabs 대사 읽기(TTS)", tts)
        def stt():
            text, words = stt_words(mp3, "scribe_v1")
            return f"받아쓰기: {text[:40]}"
        if os.path.exists(mp3):
            step("ElevenLabs 받아쓰기(STT)", stt)
    else:
        out.append("건너뜀 ElevenLabs: 바이블에 목소리가 정해진 인물이 없어 대사 읽기·받아쓰기는 확인하지 못했습니다")
    ok = sum(1 for x in out if x.startswith("OK"))
    report = "\n".join(out)
    notify(f"실제 연결 점검 {ok}/{len(out)} 통과", report[:900], "info" if ok == len(out) else "warning")
    return report


PROMPT_NEEDS = {
    "character": "나이대, 성별, 국적 인상, 얼굴형, 눈·코·입, 피부톤, 머리(길이·모양·색), 체형·키 인상, 대표 의상",
    "location": "공간 종류와 크기, 구조(창·문·가구 배치), 바닥·벽 재질과 색, 시간대, 빛(자연광·조명 색), 분위기",
    "background": "풍경 종류, 거리감, 날씨, 시간대, 빛과 색감",
    "prop": "물건 종류, 모양, 크기, 재질, 색, 무늬, 낡은 정도",
    "style": "전체 색감, 조명, 카메라 느낌(렌즈·움직임), 화면 질감",
    "music": "장르, 악기, 템포, 분위기, 세기 변화",
}
PROMPT_EXAMPLE = {
    "character": "예: 20대 초반 한국 여성, 갸름한 얼굴, 쌍꺼풀 없는 큰 눈, 맑은 피부, 어깨까지 오는 검은 생머리, 마른 체형에 키 160cm 정도, 평소 흰 셔츠에 청바지",
    "location": "예: 10평 남짓한 연습실, 한쪽 벽 전체가 거울, 회색 나무 바닥, 밤, 천장 형광등 하나만 켜져 약간 푸른빛, 조용하고 쓸쓸한 분위기",
    "background": "예: 창밖으로 보이는 서울 야경, 멀리 남산타워, 맑은 밤, 주황빛 가로등",
    "prop": "예: 손바닥만 한 낡은 은색 목걸이, 둥근 펜던트 안에 작은 사진, 체인이 군데군데 검게 변색",
    "style": "예: 차갑고 푸른 색감, 낮은 대비, 손에 든 카메라처럼 살짝 흔들림, 필름 같은 거친 질감",
    "music": "예: 저음 피아노 단음으로 시작, 느린 템포, 후반에 현악이 서서히 올라오며 긴장",
}


def safe_json(text):
    try:
        d = pick_json(text)
        return d if isinstance(d, dict) else {}
    except Exception:   # 답에 JSON이 없거나 깨짐: 빈 것으로 보고 다음 단계로
        return {}


def clean_en(text):
    en = (safe_json(text).get("prompt_en") or "").strip()
    if not en:   # JSON이 깨졌으면 "prompt_en": "…" 부분이나 본문을 그대로 쓴다
        m = re.search(r'"prompt_en"\s*:\s*"(.+?)"\s*[,}]', text, re.S)
        en = (m.group(1) if m else re.sub(r"</?json>|```\w*", "", text)).strip()
    # 이름 등 한글이 섞여 있으면 괄호째 지우고, 남은 한글 단어도 뺀다(영어 문장만 남김)
    en = re.sub(r"\s*[\(\[][^\)\]]*[가-힣][^\)\]]*[\)\]]", "", en)
    en = re.sub(r"[가-힣]+", "", en)
    en = re.sub(r"\s{2,}", " ", en).strip(" ,.;")
    return en + "." if len(en) >= 30 and len(re.findall(r"[A-Za-z]{2,}", en)) >= 6 else ""


def script_mentions(sid, name, summary, limit=12000):
    """대본 전체에서 그 항목 이름(괄호 앞 부분)이 나오는 줄과 앞뒤 줄을 모은다."""
    ov = rpc("agent_bible_overview", p_token=TOKEN, p_series=sid) or {}
    keys = [k for k in {re.sub(r"\s*\(.*?\)", "", name or "").strip(), (name or "").strip()} if len(k) >= 1]
    out = []
    for e in ov.get("episodes") or []:
        lines = (e.get("text") or "").splitlines()
        hit = set()
        for i, ln in enumerate(lines):
            if any(k in ln for k in keys):
                hit.update(range(max(0, i - 2), min(len(lines), i + 3)))
        if hit:
            out.append(f"[{e.get('number')}화]\n" + "\n".join(lines[i] for i in sorted(hit)))
    return "\n\n".join(out)[:limit]


@task("bible_prompt")
def t_bible_prompt(t):
    """작가실: 한국어로 적힌 바이블 묘사·세부 사항을 영상·사진 모델용 영어 고정 프롬프트로 옮겨 둔다.
    1) 묘사로 옮기기 → 2) 실패하면 한 번 더(더 엄격하게) →
    3) 그래도 안 되면: AI가 쓴 묘사면 대본에서 그 항목이 나오는 부분을 읽고 채움 / 대표가 쓴 묘사면 무엇이 빠졌는지 한글로 알려 줌."""
    p = t.get("payload") or {}
    info = rpc("agent_bible_photo_info", p_token=TOKEN, p_version=p.get("version_id")) or {}
    if not info:
        return "대상 버전이 없습니다(삭제됨)"
    if info.get("status") not in ("active", "proposed"):
        return "이미 다른 버전으로 바뀌었습니다"
    cat, name = info.get("category"), info.get("name")
    if p.get("ko_only"):   # 카드의 '한글로 보기': 지금 영어 프롬프트의 한국어판만 만든다
        en0 = (info.get("prompt_en") or "").strip()
        if not en0:
            return f"{name}: 아직 영어 프롬프트가 없습니다"
        progress(f"{name}: 영어 프롬프트를 한국어로 옮기는 중")
        ko = bible_ko_of_en(en0, name)
        rpc("agent_bible_set_prompt_ko", p_token=TOKEN, p_version=info["version_id"], p_ko=ko)
        return f"{name} 한글 프롬프트 {len(ko)}자"
    if p.get("from_ko"):   # 대표가 카드에서 고친 한글 프롬프트 → 영어 프롬프트에 그대로 반영
        ko = (p.get("text") or "").strip()
        if len(ko) < 5:
            raise RuntimeError("한글 프롬프트가 비어 있습니다")
        progress(f"{name}: 대표가 고친 한글 프롬프트를 영어 프롬프트로 옮기는 중")
        en = bible_en_of_ko(ko, cat, name)
        rpc("agent_bible_set_prompt", p_token=TOKEN, p_version=info["version_id"], p_prompt=en)
        rpc("agent_bible_set_prompt_ko", p_token=TOKEN, p_version=info["version_id"], p_ko=ko)
        return f"{name}: 한글 프롬프트를 영어 프롬프트로 반영({len(en)}자)"
    if (info.get("description") or "").startswith("(작가실이 사진을 보고 쓰는 중)"):
        return f"{name}: 코디네이터가 사진을 보고 쓰는 중이라 건너뜀"
    if info.get("prompt_en") and not p.get("apply_reason") and not p.get("rerun"):
        return f"{name}: 이미 영어 프롬프트가 있어 건너뜀(코디네이터가 사진을 보고 작성)"
    reason = (info.get("change_reason") or "").strip()
    by_owner = info.get("proposed_by") == "대표" and reason and "작가실" not in reason and "사진을 보고" not in reason
    reason = re.sub(r"\s*→ (작가실이|코디네이터가) 묘사·프롬프트에 반영:.*$", "", reason)   # 다시 반영할 때 이전 반영 기록은 빼고 요청만
    if p.get("apply_reason") and reason:   # 대표가 '바꾸는 이유'에 적은 요청을 한국어 묘사에 먼저 반영
        progress(f"{name}: 대표 요청('{reason[:40]}')을 묘사에 반영하는 중")
        sysm = """너는 드라마 제작팀의 코디네이터다. 대표가 바이블 항목을 고치며 남긴 요청을 지금 묘사·세부 사항에 반드시 반영해 고쳐 쓴다.
- 대표 요청이 최우선이다. 요청과 다른 기존 표현(국적 인상·나이 인상·얼굴·머리·체형·의상 등)은 요청대로 바꾼다.
  예: 요청 "어려 보이는 한국 사람 얼굴" + 기존 "Thai-Korean woman in her early twenties" → "앳되어 보이는 한국인 얼굴의 20대 초반 여성"으로 바꾸고 태국계 인상 표현은 뺀다.
- 요청과 관계없는 나머지 내용은 그대로 둔다(빠뜨리지 않는다).
- 한국어로 쓴다(기존이 영어여도 한국어로 옮겨 쓴다). 이름·실존 인물·브랜드는 넣지 않는다.
답 형식: <json>{"description": "고친 묘사 전체", "details": "고친 세부 사항 전체(없으면 빈 문자열)", "changed": "무엇을 어떻게 바꿨는지 한 줄"}</json>"""
        ask = f"분류: {cat}\n이름: {name}\n[대표 요청]\n{reason}\n\n[지금 묘사]\n{info.get('description') or '-'}\n[지금 세부 사항]\n{info.get('details') or '-'}"
        text, _ = claude("claude-opus-5-5", sysm, ask, max_tokens=3000, stage="other", note=f"바이블 묘사에 대표 요청 반영: {name}")
        d = safe_json(text)
        nd = (d.get("description") or "").strip()
        if nd and nd.strip() == (info.get("description") or "").strip():   # 그대로면 한 번 더, 더 분명하게
            text, _ = claude("claude-opus-5-5", sysm, ask + "\n\n[중요] 지난번 답이 묘사를 바꾸지 않았다. 대표 요청을 묘사에 분명히 넣어라.",
                             max_tokens=3000, stage="other", note=f"바이블 묘사에 대표 요청 반영(다시): {name}")
            d = safe_json(text)
            nd = (d.get("description") or "").strip()
        if len(nd) < 10:
            raise RuntimeError(f"대표님이 '바꾸는 이유'에 적은 요청('{reason[:60]}')을 '{name}' 묘사에 반영하지 못했습니다. "
                               f"바이블 카드 → 내용 고치기에서 묘사 칸에 바뀐 내용을 직접 적어 주세요(예: '눈매가 더 날카롭게' → 묘사에 '눈꼬리가 올라간 날카로운 눈매').")
        info["description"], info["details"] = nd, (d.get("details") or "").strip() or info.get("details")
        rpc("agent_bible_set_description", p_token=TOKEN, p_version=info["version_id"], p_description=nd, p_details=info.get("details") or "",
            p_reason=f"{reason} → 코디네이터가 묘사·프롬프트에 반영: {str(d.get('changed') or '')[:200]}")
        applied = str(d.get("changed") or "요청 반영")[:120]
    rules = f"""- 눈에 보이는 고정 특징만. 이 분류({cat})에서 담을 것: {PROMPT_NEEDS.get(cat, '눈에 보이는 특징')}.
- 세부 사항에 '바뀌면 안 되는 특징'이 있으면 반드시 포함한다. 화마다 바뀌는 상황·줄거리·성격·대사는 넣지 않는다.
- 4~8문장, 현재형, 쉼표로 이어진 묘사 위주. 이름·실존 인물·배우·브랜드는 쓰지 않는다. 한글은 한 글자도 쓰지 않는다.
- 실존 인물(배우·가수 등)을 닮았다는 표현은 이름을 빼고 그 인상을 이목구비 특징으로 바꿔 쓴다. 신체 부위를 성적으로 강조하는 표현(가슴골·노출 등)은 생성 서비스가 거절하므로 '균형 잡힌 글래머러스한 체형'처럼 전체 체형 인상으로 완곡하게 쓴다."""
    system = f"""너는 드라마 작가실의 프롬프트 담당이다. 시리즈 바이블 항목의 묘사(한국어가 섞여 있음)를 영상·사진 생성 모델에 그대로 넣을 영어 고정 프롬프트로 옮긴다.
{rules}
- 한국어 원문의 내용을 하나도 빠뜨리지 말고 꼼꼼하게 옮긴다(색·재질·수치·금지 사항까지). 원문에 없는 것을 지어내지 않는다.
- 원문이 너무 짧거나 모호해 위 특징을 거의 알 수 없으면 prompt_en을 비우고, missing에 빠진 것을 한국어로 구체적으로 적는다.
답 형식: <json>{{"prompt_en": "", "missing": ["빠진 것(한국어)"]}}</json>"""
    user = (f"분류: {cat}\n이름(참고, 프롬프트에 쓰지 말 것): {name}\n대본 속 역할: {info.get('summary') or '-'}\n"
            f"[묘사]\n{info.get('description') or '-'}\n[세부 사항]\n{info.get('details') or '-'}"
            + (f"\n[대표가 이번에 바꾸며 남긴 요청 — 묘사와 함께 반드시 반영]\n{reason}" if by_owner or p.get("apply_reason") else ""))
    progress(f"{name}: 코디네이터가 영어 프롬프트로 옮기는 중")
    text, _ = claude("claude-opus-5-5", system, user, max_tokens=3000, stage="other", note=f"바이블 영어 프롬프트: {name}")
    en, missing = clean_en(text), safe_json(text).get("missing") or []
    if not en:   # 2) 한 번 더: 형식을 더 단순하게
        progress(f"{name}: 한 번 더 시도하는 중")
        text, _ = claude("claude-opus-5-5", system, user + "\n\n[중요] 지난번 답이 형식에 맞지 않았다. 설명 없이 <json> 하나만, 영어 문장으로.",
                         max_tokens=3000, stage="other", note=f"바이블 영어 프롬프트(다시): {name}")
        en = clean_en(text)
        missing = safe_json(text).get("missing") or missing
    how = "묘사로 옮김"
    owner_wrote = (info.get("proposed_by") == "대표") and "자동" not in reason and "묘사·프롬프트에 반영" not in (info.get("change_reason") or "")
    if not en and not owner_wrote:   # 3-a) AI가 쓴 묘사 → 대본에서 채운다
        sid = info.get("series_id") or t.get("series_id")
        found = script_mentions(sid, name, info.get("summary")) if sid else ""
        progress(f"{name}: 묘사가 부족해 대본에서 '{name}'이(가) 나오는 부분을 읽고 채우는 중")
        text, _ = claude("claude-opus-5-5", system.replace("원문에 없는 것을 지어내지 않는다.",
                         "묘사가 부족하므로 아래 대본 발췌에서 드러나는 특징으로 채우고, 대본에도 없으면 이 드라마의 역할·분위기에 맞게 자연스럽게 정해 채운다(비우지 않는다)."),
                         user + f"\n\n[대본에서 '{name}'이(가) 나오는 부분]\n{found or '(대본에서 이름을 찾지 못함)'}",
                         max_tokens=3000, stage="other", note=f"바이블 영어 프롬프트(대본에서 채움): {name}")
        en = clean_en(text)
        how = "묘사가 부족해 대본에서 채움" if en else how
    if not en:
        need = PROMPT_NEEDS.get(cat, "눈에 보이는 특징")
        miss = ", ".join(str(m) for m in missing[:6]) if missing else need
        if owner_wrote:
            raise RuntimeError(f"대표님이 쓴 묘사로는 영어 프롬프트를 만들지 못했습니다(두 번 시도). 묘사가 짧거나 모호합니다. "
                               f"빠진 것: {miss}. 바이블 '{name}' 카드 → 내용 고치기에서 한글로 자세히 적어 주세요(고치면 자동으로 다시 돕니다). "
                               f"{PROMPT_EXAMPLE.get(cat, '')}")
        raise RuntimeError(f"묘사와 대본 모두에서 '{name}'의 영어 프롬프트를 만들지 못했습니다(세 번 시도). "
                           f"바이블 '{name}' 카드에서 한글 묘사를 자세히 적어 주세요(담을 것: {need}). {PROMPT_EXAMPLE.get(cat, '')}")
    rpc("agent_bible_set_prompt", p_token=TOKEN, p_version=info["version_id"], p_prompt=en)
    try:   # 카드에서 대표가 읽고 고칠 수 있게 한국어판도 함께
        rpc("agent_bible_set_prompt_ko", p_token=TOKEN, p_version=info["version_id"], p_ko=bible_ko_of_en(en, name))
    except Exception as ex:
        log(f"{name}: 한글 프롬프트 만들기 실패(영어는 그대로): {ex}")
    return f"{name} 영어 프롬프트 {len(en)}자 ({how})" + (f" · 요청 반영: {applied}" if p.get("apply_reason") and reason else "")


def bible_ko_of_en(en, name=""):
    """바이블 영어 프롬프트 → 대표가 읽고 고칠 한국어판(빠짐없이, 더하지 않고)."""
    txt, _ = claude("claude-sonnet-5-5", "너는 드라마 제작팀의 코디네이터다. 사진·영상 생성용 영어 프롬프트를 대표가 읽고 고칠 수 있게 자연스러운 한국어로 옮긴다. "
                    "내용을 하나도 빼거나 더하지 않는다(색·재질·수치·금지 사항까지). 문장은 짧게, 특징마다 쉼표나 줄로 나눠 읽기 쉽게. 답은 <json>{\"ko\": \"\"}</json>",
                    en, max_tokens=3000, stage="other", note=f"바이블 한글 프롬프트: {name}")
    ko = (safe_json(txt).get("ko") or "").strip()
    if not ko:
        raise RuntimeError("한글 프롬프트를 만들지 못했습니다")
    return ko


def bible_en_of_ko(ko, cat, name=""):
    """대표가 고친 한글 프롬프트 → 영어 프롬프트(대표 문장을 그대로 따르고, 생성 모델 규칙만 지킨다)."""
    sysm = ("너는 드라마 제작팀의 코디네이터다. 대표가 고친 한국어 프롬프트를 사진·영상 생성 모델에 넣을 영어 고정 프롬프트로 옮긴다. "
            "대표 문장의 내용을 하나도 빼거나 바꾸거나 더하지 않는다(대표 지시가 최우선). 현재형, 쉼표로 이어진 묘사 위주. "
            "한글은 한 글자도 쓰지 않는다. 이름·실존 인물·배우·브랜드 이름은 빼고 그 특징만 쓴다. 신체를 성적으로 강조하는 표현은 뜻을 살려 완곡하게. "
            "답은 <json>{\"prompt_en\": \"\"}</json>")
    for k in range(2):
        txt, _ = claude("claude-sonnet-5-5", sysm, f"분류: {cat}\n[대표 한글 프롬프트]\n{ko}" + ("\n\n[중요] 지난 답이 형식에 맞지 않았다. <json> 하나만." if k else ""),
                        max_tokens=3000, stage="other", note=f"바이블 한글→영어 프롬프트: {name}")
        en = clean_en(txt)
        if en:
            return en
    raise RuntimeError("한글 프롬프트를 영어로 옮기지 못했습니다(두 번 시도). 문장을 조금 더 구체적으로 적어 다시 눌러 주세요")


def safe_prompt(prompt, name=""):
    """코디네이터: 생성 서비스가 거절할 표현(실존 인물 닮음·성적인 신체 강조)을 뜻은 살리고 완곡하게 고친 영어 프롬프트."""
    txt, _ = claude("claude-sonnet-5-5", "너는 드라마 제작팀의 코디네이터다. 사진 생성 서비스가 안전 규정으로 거절한 영어 프롬프트를 고친다. "
                    + "실존 인물(배우·가수 등)을 닮았다는 표현은 이름을 빼고 그 인상을 이목구비 특징으로 바꿔 쓴다. 신체 부위를 성적으로 강조하는 표현(가슴골·노출 등)은 생성 서비스가 거절하므로 '균형 잡힌 글래머러스한 체형'처럼 전체 체형 인상으로 완곡하게 쓴다." + " 그 밖의 외모 특징(나이 인상·얼굴·체형·머리)은 최대한 그대로 살린다. 답은 <json>{\"prompt_en\": \"\", \"changed\": \"무엇을 바꿨는지 한국어 한 줄\"}</json>",
                    prompt, max_tokens=1500, stage="other", note=f"코디네이터: 안전 규정용 프롬프트 다듬기 {name}")
    return clean_en(txt), str(safe_json(txt).get("changed") or "")[:200]


def design_check(did):
    """코디네이터: 만들어진 사진 후보(또는 기준 사진 세트)를 프롬프트와 한 장씩 비교한다.
    글자·이름표·사원증 같은 글씨, 다른 사람, 묘사와 다른 나이·성별·머리·옷, 실사가 아닌 것 → 장마다 표시."""
    d = rpc("agent_get_photo_design", p_token=TOKEN, p_id=did) or {}
    if not d:
        return "사진 디자인이 없습니다(삭제됨)"
    name, cat = d.get("entry_name"), d.get("category")
    items = (d.get("previews") or []) if d.get("status") == "ready" else (d.get("ref_set") or []) if d.get("status") == "set_ready" else []
    items = [x for x in items if x.get("path")][:6]
    if not items:
        return f"{name}: 확인할 사진이 없습니다(상태 {d.get('status')})"
    prompt = d.get("prompt_en") or d.get("prompt") or d.get("description") or ""
    blocks = []
    for i, x in enumerate(items, 1):
        tmp = os.path.join(HOME, "work", f"dc_{uuid.uuid4().hex[:6]}.img")
        try:
            fetch_to(storage_signed_url(x.get("bucket") or "takes", x["path"], 3600), tmp)
            blocks += photo_block_large(tmp, f"[사진 {i}]{' ' + x['label'] if x.get('label') else ''}")
        except Exception as ex:
            log(f"확인용 사진 받기 실패: {ex}")
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
    if not blocks:
        raise RuntimeError("확인할 사진을 받지 못했습니다(저장소 연결 문제). 다시 시도해 주세요")
    sheet = (d.get("model") or "") == "gpt" and cat == "character"
    sheet_note = ("\n★ 이 사진은 의도된 '3칸 인물 시트'다(왼쪽 정면 전신 · 가운데 뒷모습 전신 · 오른쪽 얼굴 클로즈업, 같은 사람). 콜라주·3분할이라는 이유로 문제 삼지 않는다. "
                  "세 칸이 같은 사람인지, 얼굴·체형이 프롬프트와 맞는지, 글자가 없는지, 실사인지만 본다.\n") if sheet else ""
    system = f"""너는 드라마 제작팀의 코디네이터다. 생성된 {'인물' if cat == 'character' else '바이블'} 사진 후보를 프롬프트와 한 장씩 비교한다.{sheet_note}
장마다 확인: 1) {'인물은 얼굴(나이 인상·성별·국적 인상·이목구비)과 몸(체형·몸 비율·몸매)만 프롬프트와 맞는지 본다. 의상·액세서리·헤어스타일·배경·조명·포즈는 장면마다 바뀌므로 보지 않고 문제로 삼지 않는다' if cat == 'character' else '프롬프트의 구조·재질·색·크기와 맞는가'}
2) 사진 안에 글자가 찍혀 있지 않은가 — 이름표·사원증·명찰·자막·간판·워터마크·로고(예: '김도연' 같은 이름). 하나라도 있으면 문제
3) {'후보끼리 같은 사람으로 쓸 수 있는가(세트면 모두 같은 사람인가), ' if cat == 'character' else ''}실사 사진인가(그림·3D 아님)
match: "ok"(그대로 써도 됨) | "issue"(문제 있음). issues는 한국어로 짧게, 글자가 보이면 그 글자를 text에.
그리고 다음 생성이 더 나아지게: 문제의 원인이 프롬프트에 있으면(모호함·빠진 특징·글자를 부르는 표현: 사원증·명찰·유니폼 로고 등) prompt_improved에 고친 영어 프롬프트 전체를{'(인물은 얼굴·몸 묘사만 다듬고 의상·배경 지시는 새로 넣지 않는다)' if cat == 'character' else ''},
avoid에 생성 모델에 넣을 금지 사항(영어 짧은 구, 예: "no ID badge", "no lanyard", "not older than 25")을 준다.
문제가 바이블 묘사 자체와 다르게 나온 탓이 아니라 프롬프트가 부족한 탓이면 fix_bible_prompt를 true로.
답 형식: <json>{{"images": [{{"no": 1, "match": "ok", "issues": [], "text": ""}}], "best": [1], "summary": "한국어 한 줄(몇 장이 쓸 만한지)",
"prompt_improved": "", "avoid": [], "fix_bible_prompt": false, "improve_note": "무엇을 고쳤는지 한국어 한 줄"}}</json>"""
    progress(f"코디네이터가 {name} 사진 {len(items)}장을 프롬프트와 비교하는 중")
    text, _ = claude("claude-sonnet-5-5", system, [{"type": "text", "text": f"항목: {name} ({cat})\n[프롬프트]\n{prompt}"}] + blocks,
                     max_tokens=2500, stage="other", note=f"코디네이터 사진 확인: {name}")
    r = safe_json(text)
    imgs = {inum(x.get("no") or 0): x for x in (r.get("images") or []) if isinstance(x, dict)}
    if not imgs:
        raise RuntimeError(f"코디네이터 사진 확인 답이 형식에 맞지 않았습니다. 다시 시도하면 대부분 해결됩니다. 답 앞부분: {text.strip()[:120]!r}")
    out = []
    for i, x in enumerate(items, 1):
        v = imgs.get(i) or {}
        out.append({"path": x["path"], "ok": v.get("match") == "ok", "issues": [str(s)[:120] for s in (v.get("issues") or [])][:4],
                    "text": str(v.get("text") or "")[:60]})
    bad = sum(1 for x in out if not x["ok"])
    improved = clean_en(json.dumps({"prompt_en": r.get("prompt_improved") or ""})) if bad else ""
    avoid = [str(x)[:60] for x in (r.get("avoid") or []) if re.match(r"^[ -~]+$", str(x))][:8] if bad else []
    bible_fixed = False
    if improved and r.get("fix_bible_prompt") and d.get("cur_version_id"):   # 프롬프트가 부족했던 것이면 바이블 영어 프롬프트도 고친다(기록 남김)
        rpc("agent_bible_set_prompt", p_token=TOKEN, p_version=d["cur_version_id"], p_prompt=improved)
        rpc("agent_bible_review_save", p_token=TOKEN, p={"series_id": d.get("series_id"), "entry_id": d.get("entry_id"), "version_id": d["cur_version_id"],
            "verdict": "fixed", "checks": [{"item": "사진 후보 확인에서 프롬프트 부족", "status": "fixed", "where": "prompt", "note": str(r.get("improve_note") or "")[:200]}],
            "prompt_before": prompt[:2000], "prompt_after": improved, "summary": f"사진 후보 {bad}/{len(out)}장 문제 → 영어 프롬프트 보정"})
        bible_fixed = True
    rpc("agent_update_photo_design", p_token=TOKEN, p_id=did, p={"review": {"items": out, "best": r.get("best") or [], "summary": str(r.get("summary") or "")[:300],
                                                                         "prompt": prompt[:600], "checked_at": datetime.now().isoformat(timespec="seconds"),
                                                                         "stage": d.get("status"), "prompt_improved": improved or None, "avoid": avoid,
                                                                         "improve_note": str(r.get("improve_note") or "")[:200], "bible_fixed": bible_fixed}})
    # 쓸 만한 후보가 하나도 없으면: 대표에게 넘기지 않고 코디네이터가 고친 프롬프트로 한 번 다시 만든다(같은 사슬에서 1번만)
    redo = None
    if d.get("status") == "ready" and bad == len(out) and (improved or avoid):
        np = (improved or prompt).rstrip(". ") + (". Avoid: " + ", ".join(avoid) + "." if avoid else "")
        try:
            redo = rpc("agent_photo_redesign", p_token=TOKEN, p_from=did, p_prompt=np)
        except Exception as ex:
            log(f"자동 다시 만들기 실패: {ex}")
        if redo:
            notify(f"코디네이터: {name} 후보를 고친 프롬프트로 다시 만드는 중", str(r.get("improve_note") or r.get("summary") or "")[:200])
    auto_msg = ""
    if d.get("auto_apply") and not redo:   # 대표가 '추천하고 자동 반영'을 고른 사진: 추천 사진으로 다음 단계까지 이어서
        try:
            auto_msg = " · " + photo_auto_continue(d, out, r.get("best") or [])
        except Exception as ex:
            log(f"자동 반영 이어 하기 실패: {ex}")
            notify(f"{name} 사진 자동 반영을 끝내지 못했습니다", f"{str(ex)[:200]} — 바이블 탭에서 직접 골라 적용해 주세요", "warning")
    return f"{name} 사진 {len(out)}장 확인: 문제 {bad}장" + (" · 고친 프롬프트로 자동 다시 만드는 중" if redo else " · 다음 후보용 프롬프트 개선" if improved or avoid else "") + auto_msg


def bible_photo_upload(did, series_id, entry_id, item, i):
    """takes 저장소의 사진 → 바이블 저장소(그 항목 폴더)로 복사. 자동 반영으로 맡긴 디자인만 허가된다."""
    tmp = os.path.join(HOME, "work", f"bp_{uuid.uuid4().hex[:6]}.jpg")
    try:
        fetch_to(storage_signed_url(item.get("bucket") or "takes", item["path"], 900), tmp)
        path = f"{series_id}/{entry_id}/{int(time.time() * 1000)}-auto{i}.jpg"
        rpc("agent_bible_photo_grant", p_token=TOKEN, p_design=did, p_path=path)
        with open(tmp, "rb") as f:
            data = f.read()
        req = urllib.request.Request(f"{URL}/storage/v1/object/bible/{path}", data=data, method="POST",
                                     headers=sb_headers({"Content-Type": "image/jpeg", "x-upsert": "false", "cache-control": "3600"}))
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                resp.read()
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"바이블 저장소 올리기 실패 {e.code}: {e.read()[:200]!r}") from None
        return path
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def photo_auto_continue(d, items, best):
    """자동 반영: 후보 확인 뒤 → 추천 사진 고르기 → (인물) 얼굴 고정·기준 사진 → 기준 사진 확인 뒤 → 바이블 적용."""
    did, name = d["id"], d.get("entry_name")
    ok = [x for x in items if x.get("ok")]
    if d.get("status") == "ready":
        okp = {x["path"] for x in ok}
        prev = d.get("previews") or []
        pick = [prev[n - 1] for n in best if isinstance(n, int) and 0 < n <= len(prev) and prev[n - 1].get("path") in okp]
        pick += [x for x in prev if x.get("path") in okp and x not in pick]   # 추천 순서 먼저, 나머지 문제없는 사진으로 채움
        pick = [{"path": x["path"], "bucket": x.get("bucket") or "takes"} for x in pick][:4]
        gptd = (d.get("model") or "") == "gpt"   # 인물 시트·소품·장소 모두 GPT 1장
        if gptd:   # GPT 시트는 1장: 확인에서 문제가 있어도(자동 다시 만들기 1번 뒤) 적용하고 대표가 가볍게 손본다 — 다음 단계가 멈추지 않게
            one = (prev or [{}])[0]
            if not one.get("path"):
                cast_continue(d, "사진 없음")
                return "사진 없음"
            paths = [bible_photo_upload(did, d["series_id"], d["entry_id"], {"path": one["path"], "bucket": one.get("bucket") or "takes"}, 1)]
            res = rpc("agent_photo_auto_apply", p_token=TOKEN, p_design=did, p_paths=paths, p_soul="")
            if pick:
                notify(f"{name} GPT 시트를 바이블에 넣었습니다", "다음 인물로 넘어갑니다")
            else:
                notify(f"{name} GPT 시트를 넣었지만 코디네이터가 문제를 봤습니다", "바이블 탭에서 확인하고 필요하면 한 줄 보완해 다시 만들어 주세요", "warning")
            cast_continue(d, "적용")
            return f"GPT 시트 바이블 적용({res})"
        if not pick:
            notify(f"{name}: 추천할 만한 사진이 없습니다", "코디네이터 확인에서 모든 후보에 문제가 있었습니다. 바이블 탭에서 '새로 만들기'를 눌러 주세요", "warning")
            return "추천할 사진 없음"
        if d.get("category") == "character":
            rpc("agent_update_photo_design", p_token=TOKEN, p_id=did, p={"chosen": pick, "status": "training"})
            rpc("agent_add_task", p_token=TOKEN, p={"kind": "photo_set", "payload": {"design_id": did}})
            return f"추천 사진 {len(pick)}장으로 얼굴 고정 시작(자동 반영)"
        paths = [bible_photo_upload(did, d["series_id"], d["entry_id"], x, i) for i, x in enumerate(pick, 1)]
        res = rpc("agent_photo_auto_apply", p_token=TOKEN, p_design=did, p_paths=paths, p_soul="")
        notify(f"{name} 사진을 바이블에 넣었습니다(자동 반영)", f"코디네이터 추천 {len(paths)}장")
        return f"추천 사진 {len(paths)}장 바이블 적용({res})"
    if d.get("status") == "set_ready":
        okp = {x["path"] for x in ok}
        lst = [x for x in (d.get("chosen") or []) + (d.get("ref_set") or []) if x.get("path") and (x["path"] in okp or x in (d.get("chosen") or []))]
        if not [x for x in (d.get("ref_set") or []) if x.get("path") in okp]:
            notify(f"{name}: 기준 사진에 모두 문제가 있어 자동 반영을 멈췄습니다", "바이블 탭에서 확인해 주세요", "warning")
            return "기준 사진 모두 문제 → 자동 반영 멈춤"
        paths = [bible_photo_upload(did, d["series_id"], d["entry_id"], x, i) for i, x in enumerate(lst, 1)]
        res = rpc("agent_photo_auto_apply", p_token=TOKEN, p_design=did, p_paths=paths, p_soul=d.get("soul_id") or "")
        notify(f"{name} 얼굴 고정·기준 사진을 바이블에 넣었습니다(자동 반영)", f"사진 {len(paths)}장")
        return f"기준 사진 {len(paths)}장 바이블 적용({res})"
    return ""


# ================= 멀티샷 방식(대표 결정 12/3: 다른 제작자의 제작 방식을 그대로) =================
# 씬 → 생성(G, 한 번의 Seedance 생성 8~25초 안에 쇼트 2~8개) → 샷. 생성 리스트·샷 리스트를 감독이 만들고,
# 프롬프트는 그 제작자의 최신 틀(REFERENCES / SERIES LOOK / FORMAT & FRAMING / IDENTITY LOCK / VOICES / PERFORMANCE / LIGHTING /
# SPACE & BLOCKING / SHOTS / AUDIO / RULES / Total)로 코드가 조립한다. 첫 프레임 없이(start_image 없음) 바이블 인물 3칸 시트·소품·장소 사진을
# 참고 사진(Image n), 말하는 인물의 승인 목소리를 참고 소리(Audio n)로 넣는다(Seedance 2.5 reference-to-video = 히그스필드 omni reference).
MS_MIN, MS_MAX = 4, 25

MS_SERIES_LOOK = ("Photoreal live-action Korean TV drama, ARRI Alexa 35, spherical prime lenses, true-to-life color, fine film grain. "
                  "FACES (대표 결정 12/10: 모든 화면에서 얼굴이 깨끗하게): every face is clean and clear at every distance - healthy, even-toned, smooth skin like well-groomed "
                  "Korean drama actors with light natural makeup; no blemishes, spots, acne, moles, scars, oily shine, sweat or dirt unless written; faces are in sharp focus "
                  "and softly, flatteringly lit with a gentle key light even in dark scenes; still real skin - never waxy, plastic or glowing; makeup never changes.")
MS_FRAMING = ("{ar} FULL FRAME, edge to edge in every shot: no black bars, borders, split screen or picture-in-picture; no on-screen text, subtitles or logos. "
              "A single person or object sits in the horizontal center, eyes on the upper third. Never cut off more than a third of a head or body: "
              "in medium shots and close-ups the whole head with both eyes, the nose and the mouth stays in frame (only shots named extreme close-up or insert "
              "may show part of a face or a hand). Each shot uses exactly its written size, angle, move and lens; no two shots in a row share size and angle; "
              "camera moves are slow and smooth.")
MS_IDENTITY = ("Character images are three-panel sheets (front, back, face) of ONE person each. Copy every face EXACTLY and keep it identical in every shot and angle: "
               "the same face shape, hairline, hairstyle, eyebrows (shape, thickness, color), eyes, nose, lips, jaw, age and build; no aging, "
               "no change of hair color or makeup; close-ups clearly match the wide shots. The wardrobe below is fixed for the whole clip: nothing added or removed "
               "(no extra ties, glasses, hats or jewelry beyond what is written here). Only these named characters appear; background extras stay soft and silent.")
MS_VOICES = ("Each Korean line is spoken exactly as written, word for word, clearly and fully audible, only by the named character in their own fixed voice below, "
             "lips in exact sync; everyone else keeps their mouth closed. One speaker at a time; no unseen voices unless marked off screen; "
             "a voice never changes or swaps between shots.")
MS_NO_VOICE = "No one speaks in this clip; every mouth stays closed."
MS_PERFORMANCE = ("Natural, restrained acting like real Korean drama actors: small, real micro-expressions; the eyes and brows carry the feeling with small, "
                  "brief movements that settle again; no exaggerated or theatrical faces, no mugging; mouths move naturally with speech.")
MS_RULES = ("No mirrors or reflections of people unless written. Nobody leaves and re-enters the frame within a shot. Props stay where they are unless a shot moves them. "
            "Between shots everyone stays exactly where they were at the end of the previous shot: nobody swaps places or appears in the spot another person just left, "
            "and a wide shot shows every person who is present in the scene. No music of any kind in this clip; only sound effects, ambience and voices.")
MS_REALTIME = "Every movement plays at natural real-time speed; no slow motion unless a shot says slow motion."
MS_OPEN = "(A quick opening shot of about 2 seconds: no slow, empty lead-in; cut on to the next shot.)"
MS_BEAT = "(Start on a brief half-second beat.)"
MS_HOLD = ("The last spoken word must be completely finished at least {h} second{s} before the clip ends; never cut a line off at the end of the clip. "
           "After the final action or line, hold the frame for about {h} more second{s} with only natural ambience before the clip ends.")
MS_NOMUSIC = ("STRICT: absolutely NO background music of any kind - no score, no piano, no strings, no pads, no drones, no humming, no musical stingers. "
              "Only sound effects, natural ambience and the characters' voices.")

MS_DIRECTOR_SYS = """너는 한국 실사 숏폼 드라마의 제작감독이다. 확정 대본의 씬을 Seedance 2.5 '생성' 단위로 나눠 생성 리스트와 샷 리스트를 만든다.
생성 1개 = 한 번의 영상 생성(보통 14~25초, 짧은 교체용은 4~8초) 안에 샷 2~8개가 컷으로 이어지는 시퀀스다. 한 생성 안에서 샷이 바뀌므로 시선·동작·조명이 자연스럽게 이어진다.

[생성 나누기]
- 생성 하나 = 한 장소·이어지는 시간. 장소·시간이 바뀌면 새 생성. 긴 씬은 대사 흐름이 끊기지 않는 곳에서 2~3개로 나눈다(25초 넘지 않게).
- 대본의 대사는 한 글자도 바꾸지 않고 모두 넣는다. 지문의 행동·표정·소품도 샷으로 옮긴다. 대본 오타가 확실하면 checkpoint에 적고 고친다.
- 같은 장소에서 바로 이어지는 다음 생성이면 connect_prev: true(앞 생성의 마지막 프레임을 참고 사진으로 넣어 그 순간에서 이어 시작).

[샷] (샷 리스트 칸: 초 / 샷 크기·각도·카메라 움직임·렌즈 / 행동·동선 / 표정 변화 / 소품 / 대사 / 사운드)
- 첫 샷: 대사가 없으면 2초 이내의 빠른 도입(빈 도입 없음). 대사로 시작하면 반 박자 뒤 바로 대사.
- size: Wide / Medium wide / Medium / Medium close-up / Close-up / Extreme close-up / Insert / Two-shot / OTS 중 하나 + 누구(of RIN 등),
  angle: eye level / low angle / high angle / three-quarter / in profile / from behind / top-down, move: static / slow push-in / slow pull-out / slow pan / slow tilt up / light handheld / tracking,
  lens: 35mm(와이드)·50mm(미디엄)·85mm(클로즈업)·100mm(익스트림). 연속한 두 샷이 같은 크기·각도이면 안 된다.
- 한 생성의 샷은 보통 4~6개(샷당 2~6초). 대사 한 줄 = 보통 샷 하나, 사이사이 반응·손·소품 샷.
- action(영어, 인물은 cast의 영어 호칭으로): 1~2문장으로 간결하게 — 누가 무엇을 하는지만("Shot n (초)"·크기·렌즈는 다시 적지 않는다, 코드가 붙인다). 초 단위 시간표(0.5s, 2.8s 등)·긴 연출 설명 금지. 앞 샷 끝 자세에서 이어 시작.
  예(그 제작자 방식): "Shot 2 (3 seconds) - Medium close-up of DOHYUN, eye level, static, 50mm. A polished smile."
                    "Shot 4 (3 seconds) - Medium close-up of DOHYUN, three-quarter, static, 50mm. He studies her face for a beat; his brows draw slightly together." expression(영어): 눈·눈썹·입의 작은 변화. 느린 동작 금지(대본·대표가 지시한 경우만 "slow motion").
- 대사 샷 길이 ≥ 대사 글자 수 ÷ 5 + 1초(말이 잘리지 않게). 대사 없는 반응·손·소품 샷을 섞어 드라마처럼.
- 늘어짐 금지(대표 결정 12/7): 3~5초마다 대사·반응·제스처·구도·무빙 중 하나가 바뀐다. 대사 없는 샷은 2~3초. 같은 행동(걷기·바라보기)을 4초 넘게 끌지 않는다.
  [이 씬 목표 길이]가 주어지면 생성들의 샷 초 합이 그 길이 ±15% 안에 들게 짠다(넘치면 대사 없는 샷부터 줄인다).
- 억양: dialogue.emotion에 감정과 높낮이를 함께(영어, 예 "teasing, pitch rising", "flat then sharp", "drawn-out ending"). 밋밋한 낭독이 되지 않게.
- 내레이션: 대본의 '내레이션(인물): …'·V.O.·속마음 줄은 dialogue가 아니라 그 샷의 narration: [{"speaker": "바이블 이름", "text": "원문 그대로", "emotion": "한국어 감정·말투"}]에 넣는다.
  내레이션 샷은 대사가 없고 입을 움직이지 않는 장면(얼굴 클로즈업의 눈빛·뒷모습·손·풍경), 길이 ≥ 글자 수 ÷ 6 + 1초.
- 마지막 샷 뒤 hold_end(보통 1초, 씬의 끝·감정 여운이면 2.5초).

[인물·참고 자료]
- references: 바이블 이름 그대로, 순서 = 나오는 인물(그 시점 모습 단계 이름, 예 '린 A1') → 중요 소품 → 장소. 최대 8개. 화면에 나오는 사람만.
  인물은 반드시 넣는다. 소품·장소는 바이블에 '(사진 있음)'인 것만 넣고, 사진 없는 소품·장소는 location·props 글로 묘사한다.
  화면에 나오는 바이블 소품(사진 있음)은 꼭 references에 넣어 그 사진의 모양 그대로 쓴다(대표 결정 12/15). 장소도 사진(또는 앞 화 장면 사진)이 있으면 넣어 같은 공간으로 잇는다.
- 대사 speaker는 references에 넣은 그 인물의 이름 그대로(예: references에 '린 H'면 speaker도 '린 H').
  화면에 안 나오는 목소리(전화·방송·문밖 등)는 off_screen: true(그 사람은 references에 넣지 않고 cast에 label·voice만).
- cast: references의 인물마다 {"label": 영어 대문자 호칭(같은 사람은 단계가 달라도 같은 호칭), "face": 바이블 영어 묘사에서 변하지 않는 얼굴·머리·체형만(나이·국적 인상·얼굴형·눈썹 모양·눈·코·입·점·머리 모양·키·체형) 60단어 이내 — 장면 지시(얼굴을 안 보인다 등)는 넣지 않고 rules_extra에,
  "wardrobe": 이 생성의 옷(바이블과 다르면 "WARDROBE OVERRIDE (only face and hair come from the sheet): ..."), "voice": 목소리 묘사(나이·톤·말투, 영어 한 줄)}.
- ref_notes: 인물이 아닌 참고(소품·장소)마다 영어 짧은 묘사(눈에 보이는 것만).
[공간] location: 장소 묘사 영어 1~2문장. screen_direction: 누가 화면 왼쪽·오른쪽, 어느 쪽을 보는지, 누가 앉고 서는지(180도 규칙). 앞 생성과 같은 장소면 같은 축.
[조명] lighting: 시간대·광원·"The same light in every shot."
[소리] ambience: 장소 소리(영어). 음악은 절대 넣지 않는다(배경음악은 후반).
[규칙] rules_extra: 이 생성에만 필요한 주의(영어 짧은 문장).
[후반] narration_slot: 대본의 내레이션 자리("샷5~6 약 10초 → 내레이션 원문"), 그 자리 샷은 대사 없이 충분히 길게. checkpoint: 대표가 볼 확인 포인트(한국어, 인물 단계·의상·점·축·소품).

답은 설명 없이 <json>{"generations": [{
 "scene_no": 1, "title": "S1 장소 · 시간 (요지) 한국어", "references": ["린 A1", "오디션장"],
 "cast": {"린 A1": {"label": "RIN", "face": "", "wardrobe": "", "voice": ""}}, "ref_notes": {"오디션장": ""},
 "location": "", "screen_direction": "", "lighting": "", "connect_prev": false, "ambience": "", "rules_extra": [],
 "shots": [{"sec": 2, "size": "Wide", "angle": "eye level", "move": "static", "lens": "35mm", "action": "", "expression": "", "props": "",
            "dialogue": [{"speaker": "바이블 이름", "emotion": "영어 감정 + 높낮이", "line": "대사 원문", "off_screen": false}], "narration": [], "sound": ""}],
 "hold_end": 1, "narration_slot": "", "checkpoint": ""}]}</json>"""


def ms_place_refs(ctx, cut, video, base):
    """새 방식 생성 하나가 끝나면, 거기 나온 장소·배경(바이블에 사진 없는 것)의 장면 사진을 한 장 뽑아 그 항목의 참고 사진으로 쌓는다(최근 6장).
    다음 생성·다음 화의 감독이 그 사진을 참고로 넣어 같은 공간이 이어진다."""
    stg = cut.get("staging") if isinstance(cut.get("staging"), dict) else {}
    where = " ".join(str(x or "") for x in (cut.get("scene_heading"), stg.get("location"), stg.get("title")))
    names = list(stg.get("references") or cut.get("reference_names") or [])
    epn = int((ctx.get("episode") or {}).get("number") or 0) or None
    targets = []
    for b in ctx.get("bible") or []:
        if b.get("category") not in ("location", "background") or b.get("images") or not b.get("entry_id"):
            continue
        if not (b["name"] in names or (len(b["name"]) >= 2 and b["name"] in where)):
            continue
        if any(r.get("cut") == cut.get("code") for r in b.get("refs") or []) or sum(1 for r in b.get("refs") or [] if r.get("ep") == epn) >= 2:
            continue   # 같은 생성은 한 번, 한 화에서 한 항목에 2장까지(다른 화 사진이 밀려나지 않게)
        targets.append(b)
    if not targets:
        return
    shots = stg.get("shots") or []
    dur = media_secs(video) or float(cut.get("seconds") or 8)
    tot = sum(float(x.get("sec") or 0) for x in shots) or dur
    k, t0, at = dur / tot, 0.0, None
    for x in shots:   # 넓은 샷(공간이 잘 보이는 샷)의 가운데, 없으면 첫 샷 가운데
        ln = float(x.get("sec") or 0) * k
        if at is None and re.search(r"wide|long|establish|full|넓|전경|풀", str(x.get("size") or "") + " " + str(x.get("camera") or ""), re.I):
            at = t0 + ln / 2
        t0 += ln
    if at is None:
        at = (float(shots[0].get("sec") or 2) * k / 2) if shots else 1.0
    jpg = os.path.join(HOME, "work", f"place_{uuid.uuid4().hex[:6]}.jpg")
    ff("-ss", f"{max(0.2, min(at, dur - 0.3)):.2f}", "-i", video, "-frames:v", "1", "-q:v", "2", jpg)
    path = storage_upload(base + "_place.jpg", jpg, "image/jpeg")
    os.remove(jpg)
    for b in targets:
        rpc("agent_bible_add_ref", p_token=TOKEN, p_entry=b["entry_id"], p_path=path, p_cut=cut.get("code"), p_ep=epn)
        b["refs"] = [{"path": path, "cut": cut.get("code"), "ep": epn}] + (b.get("refs") or [])[:5]
        log(f"'{b['name']}' 장면 사진을 바이블에 쌓음: {cut.get('code')} ({at:.1f}초)")


def is_ms(cut):
    st = cut.get("staging") if isinstance(cut.get("staging"), dict) else {}
    return st.get("method") == "multishot"


def ms_method(ctx):
    return setting(ctx, "generation", "method", "multishot") == "multishot"


def _half(x):
    return round(float(x) * 2) / 2


_RR_I = ["G", "KK", "N", "D", "TT", "R", "M", "B", "PP", "S", "SS", "", "J", "JJ", "CH", "K", "T", "P", "H"]
_RR_V = ["A", "AE", "YA", "YAE", "EO", "E", "YEO", "YE", "O", "WA", "WAE", "OE", "YO", "U", "WO", "WE", "WI", "YU", "EU", "UI", "I"]
_RR_F = ["", "K", "K", "K", "N", "N", "N", "T", "L", "K", "M", "L", "L", "L", "P", "L", "M", "P", "P", "T", "T", "NG", "T", "T", "K", "T", "P", "T"]


def romanize(name):
    """한글 이름 → 영어 대문자 호칭(국어 로마자 표기 기본형). '민지' → MINJI. 괄호·단계 코드는 뺀다."""
    base = re.sub(r"\s*[\(\[].*?[\)\]]", "", name or "").strip()
    base = re.sub(r"\s+[A-Za-z]\d*$", "", base).strip()
    out = ""
    for ch in base:
        o = ord(ch) - 0xAC00
        if 0 <= o < 11172:
            out += _RR_I[o // 588] + _RR_V[(o % 588) // 28] + _RR_F[o % 28]
        elif ch.isascii() and ch.isalnum():
            out += ch.upper()
        elif ch == " ":
            out += " "
    return out.strip() or "PERSON"


def ms_lint(ctx, g):
    """감독 답을 저장 전에 고친다(이름·길이·대사 시간·인물 정보). 고친 것 목록."""
    notes = []
    shots = [s for s in (g.get("shots") or []) if isinstance(s, dict)][:8]
    for i, s in enumerate(shots):
        try:
            sec = float(s.get("sec") or 0)
        except Exception:
            sec = 0.0
        lines = [d for d in (s.get("dialogue") or []) if isinstance(d, dict) and str(d.get("line") or "").strip()]
        need = sum(len(re.sub(r"\s", "", d["line"])) for d in lines) / 5.0 + (1.0 if lines else 0)
        if i == 0 and not lines and sec > 2.5:
            sec = 2.0
        lo = max(need, 1.5)
        if sec < lo:
            notes.append(f"샷{i + 1} {sec:g}→{_half(lo + 0.25):g}초(대사 시간)")
            sec = _half(lo + 0.25)
        s["sec"] = _half(sec)
        for d in lines:
            b = bible_entry(ctx, d.get("speaker"))
            if b:
                d["speaker"] = b["name"]
        s["dialogue"] = lines
    g["shots"] = shots
    try:
        hold = float(g.get("hold_end") if g.get("hold_end") is not None else 1)
    except Exception:
        hold = 1.0
    g["hold_end"] = max(0.0, min(hold, 3.0))
    if shots and shots[-1].get("dialogue"):   # 말끝 잘림 예방(12/7): 마지막 샷에 대사가 있으면 말이 끝난 뒤 최소 1초는 머문다
        g["hold_end"] = max(g["hold_end"], 1.0)
    if shots:   # 그 제작자 방식: 끝 여유(hold)는 마지막 샷 초 안에 들어간다(대사 시간 + 여유)
        ls = shots[-1]
        need_last = (sum(len(re.sub(r"\s", "", d["line"])) for d in ls["dialogue"]) / 4.5 + 1.0) if ls["dialogue"] else 1.5
        if ls["sec"] < need_last + g["hold_end"]:
            ls["sec"] = _half(need_last + g["hold_end"] + 0.25)
    for s in shots:
        for k in ("action", "expression"):
            v = str(s.get(k) or "").strip()
            s[k] = v[:1].upper() + v[1:] if v else ""
    total = sum(s["sec"] for s in shots)
    if total > MS_MAX:
        notes.append(f"길이 {total:g}초 → {MS_MAX}초 이하로(대사 없는 샷부터 줄임)")
        for s in sorted(shots, key=lambda x: (bool(x.get("dialogue")), -x["sec"])):
            over = sum(x["sec"] for x in shots) - MS_MAX
            if over <= 0:
                break
            s["sec"] = _half(s["sec"] - min(over, max(0, s["sec"] - 1.5)))
    refs, seen = [], set()
    for n in g.get("references") or []:
        b = bible_entry(ctx, n)
        if not b:
            notes.append(f"바이블에 없는 참고 '{n}' 뺌")
            continue
        if b["name"] not in seen:
            seen.add(b["name"])
            refs.append(b["name"])
    def root_of(b):
        return (b.get("same_as") or b.get("name") or "").strip()
    stage_of_root = {}
    for n in refs:
        b = bible_entry(ctx, n) or {}
        if b.get("category") == "character":
            stage_of_root.setdefault(root_of(b), n)
    for s in shots:   # 대사가 원래 인물 이름('린')으로 적혀도, 참고에 그 사람의 단계('린 H')가 있으면 그 단계로(같은 사람이 두 번 들어가지 않게)
        for d in s["dialogue"]:
            b = bible_entry(ctx, d["speaker"]) or {}
            if b.get("category") == "character" and b["name"] not in refs and root_of(b) in stage_of_root:
                d["speaker"] = stage_of_root[root_of(b)]
    for s in shots:   # 말하는 인물이 참고에 없으면 넣는다(화면에 나오는 사람)
        for d in s["dialogue"]:
            b = bible_entry(ctx, d["speaker"])
            if d.get("off_screen") or re.search(r"off.?screen|\(E\)|\bV\.O\.?|\bvoice.?over\b", d.get("emotion") or "", re.I):
                d["off_screen"] = True
                continue
            if b and b.get("category") == "character" and b["name"] not in seen:
                seen.add(b["name"])
                refs.insert(sum(1 for r in refs if (bible_entry(ctx, r) or {}).get("category") == "character"), b["name"])
                notes.append(f"말하는 인물 '{b['name']}' 참고에 추가")
    g["references"] = refs[:8]
    cast_in = g.get("cast") or {}
    cast = {}
    for n in g["references"]:
        b = bible_entry(ctx, n) or {}
        if b.get("category") != "character":
            continue
        c = cast_in.get(n) or next((v for k, v in cast_in.items() if bible_entry(ctx, k) and bible_entry(ctx, k)["name"] == n), None) \
            or next((v for k, v in cast_in.items() if bible_entry(ctx, k) and root_of(bible_entry(ctx, k)) == root_of(b)), None) or {}
        lab = re.sub(r"[^A-Z0-9 \-]", "", str(c.get("label") or "").upper()).strip()
        if not lab:
            root = bible_entry(ctx, b.get("same_as")) if b.get("same_as") else None
            lab = romanize((root or b).get("name"))
            notes.append(f"'{n}' 영어 호칭이 없어 {lab}로")
        face = str(c.get("face") or b.get("prompt_en") or b.get("description") or "")
        face = " ".join(x for x in re.split(r"(?<=\.)\s+", face) if not re.search(r"\b(in this (scene|clip|generation|shot)|never (her|his) (full )?face|only (her|his) back|single photorealistic|not a collage|one frame|character sheet)\b", x, re.I))
        cast[n] = {"label": lab, "face": face[:520],
                   "wardrobe": str(c.get("wardrobe") or "as in the sheet")[:500], "voice": str(c.get("voice") or "")[:200]}
    for s in shots:   # 화면 밖 목소리(E): 사진 없이 호칭·목소리만
        for d in s["dialogue"]:
            n = d["speaker"]
            if n in cast:
                continue
            b = bible_entry(ctx, n) or {}
            c = cast_in.get(n) or {}
            lab = re.sub(r"[^A-Z0-9 \-]", "", str(c.get("label") or "").upper()).strip() or romanize(b.get("same_as") or b.get("name") or n)
            cast[n] = {"label": lab, "face": "", "wardrobe": "", "voice": str(c.get("voice") or "")[:200], "off_screen": True}
    g["cast"] = cast
    g["ref_notes"] = {k: str(v)[:300] for k, v in (g.get("ref_notes") or {}).items()}
    # 영어 칸 안의 한글 인물 이름 → 영어 호칭(Seedance가 Image 번호의 인물과 연결하게)
    names = sorted(((n, c["label"]) for n, c in cast.items()), key=lambda x: -len(x[0]))
    names += [(re.sub(r"\s+[A-Za-z]\d*$|\s*\(.*?\)", "", n).strip(), lab) for n, lab in list(names)]
    for s in shots:
        for k in ("action", "expression", "props"):
            v = str(s.get(k) or "")
            for n, lab in names:
                if n and n in v:
                    v = v.replace(n, lab)
            s[k] = v
    for k in ("screen_direction", "location"):
        v = str(g.get(k) or "")
        for n, lab in names:
            if n and n in v:
                v = v.replace(n, lab)
        g[k] = v
    return notes


def ms_label(g, name):
    c = (g.get("cast") or {}).get(name)
    if c:
        return c["label"]
    base = re.sub(r"\s*\(.*?\)", "", name or "").strip()
    for k, v in (g.get("cast") or {}).items():
        if re.sub(r"\s*\(.*?\)|\s+[A-Z]\d*$", "", k).strip() == re.sub(r"\s+[A-Z]\d*$", "", base):
            return v["label"]
    return (name or "SOMEONE").upper()


def ms_clean_action(text, cam=""):
    """감독이 행동 칸에 샷 머리('Shot 2 (4 seconds) - ...')나 카메라 문구를 다시 적으면 지운다(같은 샷에 초가 두 번 적히던 문제)."""
    t = str(text or "").strip()
    t = re.sub(r"^\s*Shot\s*\d+\s*\([^)]*\)\s*[-–—:]\s*", "", t, flags=re.I)
    t = re.sub(r"^\((A quick opening shot[^)]*|Start on a brief half-second beat\.?)\)\s*", "", t, flags=re.I)
    if cam and t.lower().startswith(cam.lower()):
        t = t[len(cam):].lstrip(",.;: ")
    else:   # 크기·각도·움직임·렌즈를 앞에 다시 적은 경우(일부만 같아도)
        parts = [x.strip().lower() for x in cam.split(",") if x.strip()]
        head = re.match(r"^([^.]*?\b\d{2,3}mm\b)[,.]?\s*", t)
        if head and parts and sum(1 for x in parts if x in head.group(1).lower()) >= 2:
            t = t[head.end():]
    return t[:1].upper() + t[1:] if t else t


def scene_bible_props(ctx, body, epno=None):
    """이 씬에 나오는 바이블 소품(사진 있음): 대본 글에 이름이 나오거나, 씬에 나오는 인물의 고정 특징에 '이 화 + 소품 이름'이 적힌 것.
    (대표 요청 12/22: 《조선에 떨어진 화장품 재벌》 1화 AI 안경이 컷마다 다르게 나옴 — 바이블 소품은 인물만큼 중요)"""
    sq = lambda x: re.sub(r"\s+", "", str(x or ""))
    base = lambda n: re.sub(r"\s*[\(\[].*?[\)\]]\s*", "", n or "").strip()
    cb = sq(body)
    bl = ctx.get("bible") or []
    chars = [b for b in bl if b.get("category") == "character" and len(sq(base(b.get("name")))) >= 1 and sq(base(b.get("name"))) in cb]
    out = []
    for p in bl:
        if p.get("category") != "prop" or not p.get("images"):
            continue
        eps = p.get("apply_eps") or []
        if eps and epno is not None and int(epno) not in [int(x) for x in eps if str(x).isdigit()]:
            continue   # 나오는 화가 정해진 소품은 그 화에서만(예: 'AI 안경'은 1화, 'AI 안경 (금 간)'은 2화부터 — 12/22)
        full, nm = sq(p.get("name")), sq(base(p.get("name")))
        if len(nm) < 2:
            continue
        # 괄호 붙은 이름('AI 안경 (금 간)')은 나오는 화가 정해져 있을 때만 바탕 이름('AI 안경')으로도 찾는다
        keys = [full] + ([nm] if nm != full and eps else []) + ([nm] if nm == full else [])
        owners = [c.get("name") for c in chars if any(k in sq(c.get("details")) for k in keys) and (epno is None or f"{epno}화" in sq(c.get("details")))]
        if any(k in cb for k in keys) or owners:
            out.append({"name": p.get("name"), "owners": owners})
    return out


def ms_enforce_props(ctx, g, props):
    """감독이 빠뜨려도 이 씬의 바이블 소품 사진을 참고 사진으로 넣고, 화면에 나오면 사진과 똑같이 보이게 못 박는다."""
    if not props:
        return []
    refs = list(g.get("references") or [])
    cats = {n: (bible_entry(ctx, n) or {}).get("category") for n in refs}
    people = [n for n in refs if cats.get(n) == "character"]
    if not people:
        return []
    added = []
    gtxt = json.dumps({k: v for k, v in g.items() if k != "references"}, ensure_ascii=False)
    for p in props:
        if p["name"] in refs:
            g.setdefault("prop_locks", []).append(p["name"])
            continue
        # 이 생성 글(샷·의상·소품 칸)에 그 소품이 나올 때만: 한국어 바이블 이름 또는 영어 묘사의 머리 명사(예: AI 안경 → glasses).
        # 대본상 '벗겨진 뒤'처럼 안 나오는 생성에 억지로 씌우지 않으려고(12/22)
        en = re.split(r"\s+with\s+|[,.;:]", (bible_entry(ctx, p["name"]) or {}).get("prompt_en") or "", maxsplit=1)[0].strip()
        head = (en.split() or [""])[-1].lower()
        if not (re.sub(r"\s+", "", p["name"]) in re.sub(r"\s+", "", gtxt) or (len(head) >= 4 and re.search(rf"\b{re.escape(head)}\b", gtxt.lower()))):
            continue
        if p["owners"] and not any(re.sub(r"\s*[\(\[].*", "", o) in " ".join(people) for o in p["owners"]):
            continue   # 그 소품을 지닌 인물이 이 생성에 안 나오면 넣지 않는다
        if len(refs) >= 8:
            continue
        k = max((i for i, n in enumerate(refs) if cats.get(n) in ("character", "prop")), default=-1) + 1   # 인물·소품 뒤, 장소 앞
        refs.insert(k, p["name"])
        cats[p["name"]] = "prop"
        g.setdefault("prop_locks", []).append(p["name"])
        added.append(p["name"])
    g["references"] = refs
    return added


def ms_ref_lines(ctx, g, prev_frame=False):
    """레퍼런스 업로드 순서(이미지 번호 = 이 순서)."""
    out = []
    for n in g.get("references") or []:
        b = bible_entry(ctx, n) or {}
        if b.get("category") == "character":
            out.append((n, f"{ms_label(g, n)}'s character sheet ({n})."))
        else:
            d = (g.get("ref_notes") or {}).get(n) or re.sub(r"\s+", " ", b.get("prompt_en") or b.get("description") or "")[:200]
            out.append((n, f"{n}: {d.strip().rstrip('.')}." if d else f"{n}."))
    if prev_frame:
        out.append(("__prev__", "the LAST FRAME of the previous clip. This clip continues directly from it: the same people in the same places and postures "
                                "(who sits, who stands, on which side), the same wardrobe, props, light and camera side."))
    return out


def ms_prompt(ctx, g, audio_names=None, prev_frame=False):
    """감독 JSON → 그 제작자의 최신 프롬프트 틀 그대로(영어 칸 + 한국어 대사)."""
    ar = setting(ctx, "generation", "aspect_ratio", "9:16")
    audio_names = audio_names or []
    out = ["REFERENCES"]
    refs = ms_ref_lines(ctx, g, prev_frame)
    img_no = {}
    for k, (n, line) in enumerate(refs, 1):
        img_no[n] = k
        out.append(f"Image {k} = {line}")
    for j, n in enumerate(audio_names, 1):
        lab = ms_label(g, n)
        out.append(f"Audio {j} = {lab}'s approved voice ({re.sub(r'[(（].*', '', n).strip()}). Every {lab} line must use exactly this voice and timbre; do not reuse its words.")
    out += ["", "SERIES LOOK", MS_SERIES_LOOK, "", "FORMAT & FRAMING", MS_FRAMING.format(ar=ar), "", "IDENTITY LOCK", MS_IDENTITY]
    for n, c in (g.get("cast") or {}).items():
        if c.get("off_screen") or n not in img_no:
            continue
        out.append(f"{c['label']} = Image {img_no.get(n, '?')}. FACE: {c['face'].strip().rstrip('.')}. WARDROBE (fixed for the whole clip): {c['wardrobe'].strip().rstrip('.')}.")
    for n in dict.fromkeys(g.get("prop_locks") or []):   # 바이블 소품: 인물만큼 엄격하게
        if n in img_no:
            out.append(f"PROP {n} = Image {img_no[n]}. Whenever it is on screen (worn, held or lying somewhere) it looks EXACTLY like Image {img_no[n]}: "
                       f"the same design, shape, size, color, material and details in every shot; never a different or generic version.")
    speakers = []
    for s in g.get("shots") or []:
        for d in s.get("dialogue") or []:
            if d["speaker"] not in speakers:
                speakers.append(d["speaker"])
    out += ["", "VOICES"]
    if speakers:
        out.append(MS_VOICES)
        for n in speakers:
            v = ((g.get("cast") or {}).get(n) or {}).get("voice") or "natural voice"
            out.append(f"{ms_label(g, n)}: {v.strip().rstrip('.')}.")
    else:
        out.append(MS_NO_VOICE)
    out += ["", "PERFORMANCE", MS_PERFORMANCE]
    if g.get("lighting"):
        lt = g["lighting"].strip().rstrip(".") + "."
        out += ["", "LIGHTING", lt if "same light" in lt.lower() else lt + " The same light in every shot."]
    sp = " ".join(x.strip().rstrip(".") + "." for x in (g.get("location"), ) if x and x.strip())
    if g.get("screen_direction"):
        sp += (" " if sp else "") + "SCREEN DIRECTION (180-degree rule): " + g["screen_direction"].strip().rstrip(".") + \
              ". The camera stays on one side of this line in every shot (180-degree rule), over-the-shoulder shots included."
    if sp:
        out += ["", "SPACE & BLOCKING", sp]
    out += ["", "SHOTS"]
    shots = g.get("shots") or []
    hold = float(g.get("hold_end") or 0)
    hold_txt = MS_HOLD.format(h=f"{hold:g}", s="" if hold == 1 else "s") if hold > 0 else ""
    for i, s in enumerate(shots, 1):
        pre = (MS_OPEN if not s.get("dialogue") and s["sec"] <= 2.5 else MS_BEAT) + " " if i == 1 else ""
        cam = ", ".join(x.strip() for x in (s.get("size"), s.get("angle"), s.get("move"), s.get("lens")) if x and str(x).strip())
        body = " ".join(str(x).strip().rstrip(".") + "." for x in (ms_clean_action(s.get("action"), cam), s.get("expression")) if x and str(x).strip())
        if s.get("props"):
            body += f" {str(s['props']).strip().rstrip('.')}."
        line = f"Shot {i} ({s['sec']:g} seconds) - {pre}" + (cam + ". " if cam else "") + body
        dl = [f"{ms_label(g, d['speaker'])}{'(E)' if d.get('off_screen') else ''} ({(d.get('emotion') or 'natural').strip()}{', off screen' if d.get('off_screen') else ''}): \"{d['line'].strip()}\"" for d in s.get("dialogue") or []]
        if i == len(shots) and hold_txt:
            if dl:
                dl[-1] += " " + hold_txt
            else:
                line += " " + hold_txt
        out.append(line.strip())
        out += dl
    amb = re.sub(r"[,.;]?\s*no (background )?music[^,.;]*", "", (g.get("ambience") or "natural room tone"), flags=re.I).strip().rstrip(".,; ") or "natural room tone"
    if speakers:
        vs = " ".join(f"{ms_label(g, n)} speaks in exactly the voice of Audio {audio_names.index(n) + 1}." for n in speakers if n in audio_names)
        audio = f"Native audio: {amb}, no music. Korean dialogue with natural lip sync, only the characters named above. " + (vs + " " if vs else "") + MS_NOMUSIC
    else:
        audio = f"Native audio: {amb}, no music. No dialogue: nobody speaks. " + MS_NOMUSIC
    out += ["", "AUDIO", audio]
    extra = " ".join(r.strip().rstrip(".") + "." for r in (g.get("rules_extra") or []) if isinstance(r, str) and r.strip())
    rt = "" if any("slow motion" in str(s.get("move") or "") + str(s.get("action") or "") for s in shots) else " " + MS_REALTIME
    out += ["", "RULES", (extra + " " if extra else "") + MS_RULES + rt]
    total = sum(s["sec"] for s in shots)
    out += ["", f"Total: {total:g}s / {len(shots)} shots / {ar}"]
    return "\n".join(out)


def ms_speakers(g):
    seen = []
    for s in g.get("shots") or []:
        for d in s.get("dialogue") or []:
            if d.get("speaker") and d["speaker"] not in seen:
                seen.append(d["speaker"])
    return seen


@task("director")
def t_director_dispatch(t):
    """감독 일: 새 방식(멀티샷 생성 리스트·샷 리스트)이 기본. 컷 하나 보완·앞뒤 연결 점검은 그 컷의 방식대로."""
    p = t.get("payload") or {}
    if p.get("cut_id"):
        cut = rpc("agent_get_cut", p_token=TOKEN, p_id=p["cut_id"]) or {}
        if is_ms(cut):
            return ms_revise(t, cut)
        return t_director(t)
    if not p.get("edge_check") and not p.get("legacy"):
        ctx0 = rpc("agent_context", p_token=TOKEN, p_episode=t["episode_id"], p_version=p.get("script_version_id"))
        if ms_method(ctx0):
            return ms_director(t, ctx0)
    return t_director(t)


def ms_system(ctx):
    return MS_DIRECTOR_SYS + speech_block(ctx) + role_lessons_block(series_lessons((ctx.get("series") or {}).get("id")), "감독") + f"""

[시리즈 바이블 — 참고 자료 이름은 여기 이름 그대로. 인물 얼굴·체형은 영어 묘사를 따른다]
{bible_text(ctx, 150)}"""


def ms_cut_from(ctx, epno, no, gi, head, g):
    fixes = ms_lint(ctx, g)
    if not g["shots"]:
        return None, fixes
    for sh in g["shots"]:   # 내레이션이 흐르는 샷: 입을 움직이지 않는다(목소리는 후반에 따로)
        nar = [x for x in (sh.get("narration") or []) if isinstance(x, dict) and (x.get("text") or "").strip()]
        sh["narration"] = nar
        if nar and not sh.get("dialogue") and "No one speaks" not in (sh.get("action") or ""):
            sh["action"] = ((sh.get("action") or "").rstrip(". ") + ". No one speaks; lips stay closed.").lstrip(". ")
    spk = ms_speakers(g)[:3]
    prev = bool(g.get("connect_prev"))
    prompt = ms_prompt(ctx, g, spk, prev_frame=prev)
    secs = sum(s["sec"] for s in g["shots"])
    seconds = max(4, min(30, int(math.ceil(secs))))
    usd = est_cut_usd(ctx, seconds, g["references"])
    dlg = "\n".join(f"{d['speaker']}: {d['line']}" for s in g["shots"] for d in s.get("dialogue") or [])
    ref_order = [f"{i}) {n}" for i, (n, _) in enumerate(ms_ref_lines(ctx, g, prev), 1) if n != "__prev__"] + \
                ([f"{len(g['references']) + 1}) 앞 생성 마지막 프레임"] if prev else []) + [f"오디오) {n} 승인 목소리" for n in spk]
    return {"cut_no": gi, "code": f"E{epno:02d}-S{no:02d}-G{gi:02d}", "scene_heading": head or g.get("title"), "seconds": seconds,
            "summary": g.get("title") or "", "dialogue": dlg, "emotion": "", "prompt": prompt,
            "reference_names": g["references"], "camera": f"{len(g['shots'])} shots", "director_note": g.get("checkpoint") or "",
            "resolution": setting(ctx, "generation", "resolution", "480p"), "est_usd": usd,
            "voice_lines": [{"speaker": d["speaker"], "text": d["line"], "direction": d.get("emotion") or "", "tags": ""}
                            for s in g["shots"] for d in s.get("dialogue") or []],
            "continue_prev": False,
            "staging": {"method": "multishot", "title": g.get("title") or "", "shots": g["shots"], "cast": g["cast"], "ref_notes": g["ref_notes"],
                        "references": g["references"], "voices": spk, "location": g.get("location") or "", "screen_direction": g.get("screen_direction") or "",
                        "lighting": g.get("lighting") or "", "ambience": g.get("ambience") or "", "rules_extra": g.get("rules_extra") or [],
                        "hold_end": g.get("hold_end"), "connect_prev": prev, "narration_slot": g.get("narration_slot") or "",
                        "checkpoint": g.get("checkpoint") or "", "ref_order": ref_order, "lint": fixes, "secs": secs,
                        "first_frame": "없음", "connect": "앞 생성 마지막 프레임에서 이어짐" if prev else "단독 생성",
                        "auto_prompt": hashlib.sha1(prompt.encode()).hexdigest()[:16]}}, fixes


def ms_director(t, ctx):
    ep, p = t["episode_id"], t.get("payload") or {}
    script = ctx.get("script")
    if not script:
        raise RuntimeError("확정된 대본이 없습니다. 대본 탭에서 정리본을 확정해 주세요")
    e = ctx.get("episode") or {}
    epno = int(e.get("number") or 0)
    dmodel = setting(ctx, "generation", "claude_director", "claude-opus-5-5")
    all_sc = split_scenes(script["content"])
    want = set(int(x) for x in (p.get("scenes") or []))
    todo = [s for s in all_sc if (not want or s[0] in want) and s[0]]
    if not todo:
        raise RuntimeError(f"{epno}화 확정 대본에서 설계할 씬을 찾지 못했습니다(요청 {sorted(want) or '전체'})")
    heads = "\n".join(h for _, h, _ in all_sc if h)
    system = ms_system(ctx)
    tgt = target_secs(ctx)
    wsum = sum(len(re.sub(r"\s", "", b)) for n0, _, b in all_sc if n0) or 1
    scene_target = {n0: max(6, round(tgt * len(re.sub(r"\s", "", b)) / wsum)) for n0, _, b in all_sc if n0}
    saved, notes_all, prev_tail, total_usd = 0, [], "", 0.0
    for no, head, body in todo:
        i0 = next((i for i, s in enumerate(all_sc) if s[0] == no), 0)
        prev = all_sc[i0 - 1][2][-2500:] if i0 > 0 else ""
        if not prev_tail and i0 > 0:   # 앞 씬이 이미 설계돼 있으면 그 마지막 생성의 마지막 샷
            pcs = [c for c in rpc("agent_list_cuts", p_token=TOKEN, p_episode=ep, p_scene=all_sc[i0 - 1][0]) or [] if is_ms(c)]
            if pcs:
                lc = sorted(pcs, key=lambda c: c["cut_no"])[-1]
                ls = ((lc.get("staging") or {}).get("shots") or [{}])[-1]
                prev_tail = f"{lc['code']} 마지막 샷: {ls.get('size')} · {ls.get('action')} / 축: {(lc.get('staging') or {}).get('screen_direction') or ''}"[:600]
        sprops = scene_bible_props(ctx, body, epno)
        user = f"""{epno}화 「{e.get('title') or ''}」 S#{no}을 생성 리스트·샷 리스트로 설계해 주세요.

[대표 연출 메모 — 필수는 반드시 반영]
{notes_text(ctx)}

[직전 화가 끝났을 때 상태]
{continuity_text(ctx)}

[이 화 씬 목록]
{heads or '-'}
{('[바로 앞 씬 끝부분(흐름 참고, 설계하지 말 것)]' + chr(10) + prev + chr(10)) if prev else ''}{('[바로 앞 생성의 마지막 샷(같은 장소로 이어지면 그 자세·축에서)]' + chr(10) + prev_tail + chr(10)) if prev_tail else ''}
[이 씬 목표 길이] 약 {scene_target.get(no, 15)}초(한 화 목표 {tgt}초를 씬 분량대로 나눈 값 — 샷 초 합이 ±15% 안)

[설계할 대본 S#{no}]
{body}""" + (("\n\n[★이 씬의 바이블 소품 — 인물만큼 중요] " + ", ".join(p["name"] + (f"({'·'.join(p['owners'])}이(가) 지님)" if p["owners"] else "") for p in sprops)
              + "\n이 소품이 화면에 보이는 생성은 references에 반드시 넣고(사진 그대로), 그 인물의 wardrobe·샷 action에도 적는다. 대본·고정 특징에 '없어진다·벗겨진다'처럼 적힌 뒤의 샷에는 넣지 않는다.")
             if sprops else "")
        progress(f"{epno}화 S#{no} 생성 리스트·샷 리스트 설계 중")
        gens = []
        for attempt in range(2):
            # 16000토큰이면 대사·샷이 많은 씬(《조선에 떨어진 화장품 재벌》 1화 S#2)에서 답이 잘려 형식이 깨졌다(12/22) → 넉넉히, 다시 시도 땐 더 크게
            text, _ = claude(dmodel, system, user + ("\n\n[중요] 지난 답 형식이 깨졌다. <json>{\"generations\": [...]}</json> 하나만. 설명 문장 없이 JSON만." if attempt else ""),
                             max_tokens=(32000, 64000)[attempt], stage="director", episode_id=ep, scene_no=no, note=f"{epno}화 S#{no} 생성 리스트·샷 리스트")
            d = safe_json(text)
            gens = [g for g in (d.get("generations") or []) if isinstance(g, dict) and g.get("shots")]
            if gens:
                break
        if not gens:
            notes_all.append(f"S#{no}: 감독 답이 형식에 맞지 않아 설계 못 함")
            continue
        cuts = []
        for gi, g in enumerate(gens, 1):
            addp = ms_enforce_props(ctx, g, sprops)
            c, fixes = ms_cut_from(ctx, epno, no, gi, head, g)
            if addp:
                fixes = list(fixes or []) + [f"바이블 소품 참고 사진 추가: {', '.join(addp)}"]
            if not c:
                continue
            cuts.append(c)
            total_usd += c["est_usd"] or 0
            if fixes:
                notes_all.append(f"{c['code']}: " + ", ".join(fixes))
            last = g["shots"][-1]
            prev_tail = f"{c['code']} 마지막 샷: {last.get('size')} · {last.get('action')} / 축: {g.get('screen_direction') or ''}"[:600]
        for sp_ in sprops:   # 대본에 나오는 바이블 소품이 어느 생성에도 안 들어갔으면 알린다(대표가 확인)
            if not any(sp_["name"] in (c.get("reference_names") or []) for c in cuts):
                notes_all.append(f"S#{no}: ⚠ 바이블 소품 '{sp_['name']}'이(가) 대본에 나오지만 어느 생성에도 참고 사진으로 들어가지 않았습니다 — 생성 리스트에서 확인")
        guard_mine()
        saved += rpc("agent_save_cuts", p_token=TOKEN, p_episode=ep, p_version=script["id"], p_scene=no, p_cuts=cuts) or 0
        for c in rpc("agent_list_cuts", p_token=TOKEN, p_episode=ep, p_scene=no) or []:   # 첫 프레임이 없는 방식: 바로 '준비됨'
            if is_ms(c) and c.get("prep_status") in ("none", None, "failed", "fix"):
                rpc("agent_update_cut", p_token=TOKEN, p_id=c["id"], p={"prep_status": "ready"})
    notify(f"{epno}화 생성 리스트·샷 리스트 완료", f"씬 {len(todo)}개 · 생성 {saved}개 · 예상 ${total_usd:.2f}\n제작 탭에서 생성 리스트·샷 리스트를 보고 생성 승인을 눌러 주세요"
           + ("\n" + "\n".join(notes_all[:6]) if notes_all else ""))
    return f"씬 {len(todo)}개 · 생성 {saved}개 설계(생성 리스트·샷 리스트) · 예상 ${total_usd:.2f}" + (" · " + " / ".join(notes_all[:4]) if notes_all else "")


def ms_revise(t, cut):
    """생성 하나 보완(대표 '보완해서 다시 만들기'): 지금 샷 리스트 + 대표 요청 → 감독이 그 생성만 다시 설계(v2)."""
    ep = cut["episode_id"]
    ctx = rpc("agent_context", p_token=TOKEN, p_episode=ep, p_version=cut.get("script_version_id"))
    e = ctx.get("episode") or {}
    epno = int(e.get("number") or 0)
    st = cut.get("staging") or {}
    cur = {k: st.get(k) for k in ("title", "references", "cast", "ref_notes", "location", "screen_direction", "lighting", "connect_prev", "ambience",
                                  "rules_extra", "shots", "hold_end", "narration_slot", "checkpoint")}
    body = next((b for n, _, b in split_scenes((ctx.get("script") or {}).get("content") or "") if n == cut["scene_no"]), "")
    sprops = scene_bible_props(ctx, body, epno)   # 보완할 때도 바이블 소품은 인물만큼 지킨다(12/22)
    props_txt = ("\n[★이 씬의 바이블 소품 — 인물만큼 중요] " + ", ".join(p["name"] + (f"({'·'.join(p['owners'])}이(가) 지님)" if p["owners"] else "") for p in sprops)
                 + "\n이 소품이 화면에 보이는 생성은 references에 반드시 넣고(사진 그대로), 그 인물의 wardrobe·샷 action에도 적는다. '없어진다·벗겨진다'처럼 적힌 뒤의 샷에는 넣지 않는다.\n") if sprops else ""
    user = f"""{epno}화 {cut['code']} 생성을 대표 요청대로 고쳐 다시 설계한다(v2). 같은 대사·같은 장면 범위, 요청한 것만 바꾸고 나머지는 지금 설계를 지킨다.
[대표 요청 — 최우선]
{cut.get('fix_request') or '(없음: 지금 설계를 더 좋게)'}

[지금 생성 설계(JSON)]
{json.dumps(cur, ensure_ascii=False)[:9000]}

[이 씬 대본]
{body[:5000]}
{props_txt}
답은 생성 하나만: <json>{{"generations": [{{...}}]}}</json>"""
    dmodel = setting(ctx, "generation", "claude_director", "claude-opus-5-5")
    text, _ = claude(dmodel, ms_system(ctx), user, max_tokens=12000, stage="director", episode_id=ep, scene_no=cut["scene_no"], cut_code=cut.get("code"),
                     note=f"{cut.get('code')} 생성 보완")
    g = next((x for x in (safe_json(text).get("generations") or []) if isinstance(x, dict) and x.get("shots")), None)
    if not g:
        raise RuntimeError("감독 보완 답이 형식에 맞지 않았습니다. 다시 시도해 주세요")
    addp = ms_enforce_props(ctx, g, sprops)
    c, fixes = ms_cut_from(ctx, epno, cut["scene_no"], cut["cut_no"], cut.get("scene_heading"), g)
    if addp:
        fixes = list(fixes or []) + [f"바이블 소품 참고 사진 추가: {', '.join(addp)}"]
    if not c:
        raise RuntimeError("감독 보완 결과에 샷이 없습니다")
    approved = owner_approved(cut["id"])
    rpc("agent_update_cut", p_token=TOKEN, p_id=cut["id"], p={
        "prompt": c["prompt"], "staging": {**c["staging"], "version": int(st.get("version") or 1) + 1, "fixed_by": cut.get("fix_request") or ""},
        "director_note": c["director_note"], "reference_names": c["reference_names"], "est_usd": c["est_usd"], "clear_fix": True,
        "seconds": c["seconds"], "dialogue": c["dialogue"], "summary": c["summary"], "voice_lines": c["voice_lines"], "prep_status": "ready",
        **({} if approved else {"status": "designed"})})
    return f"{cut['code']} 보완(v{int(st.get('version') or 1) + 1}) · {c['seconds']}초 · 샷 {len(g['shots'])}개" + (" · " + ", ".join(fixes) if fixes else "")


_MS_VOICE = {}


def ms_voice_ref(ctx, ep, name):
    """말하는 인물의 승인 목소리 → 참고 소리(8초 이하). 바이블에 저장된 영상 속 목소리 파일, 없으면 ElevenLabs 목소리로 짧은 샘플."""
    info = rpc("agent_voice_of", p_token=TOKEN, p_episode=ep, p_name=name) or {}
    vp, vid = info.get("voice_path") or "", info.get("voice_id") or ""
    key = vp or vid
    if not key:
        return None
    if key in _MS_VOICE:
        return storage_signed_url("takes", _MS_VOICE[key], 7200)
    work = os.path.join(HOME, "work", f"mv_{uuid.uuid4().hex[:6]}")
    os.makedirs(work, exist_ok=True)
    try:
        src = os.path.join(work, "src")
        if vp:
            bucket, path = ("takes", vp[6:]) if vp.startswith("takes:") else ("bible", vp)
            fetch_to(storage_signed_url(bucket, path, 900), src)
        else:
            with open(src, "wb") as f:
                f.write(tts_line(vid, "안녕하세요. 오늘은 정말 긴 하루였어요. 그래도 끝까지 해 볼게요. 고마워요, 진심으로요.", "", "eleven_multilingual_v2"))
        out = os.path.join(work, "v.mp3")
        ff("-i", src, "-vn", "-t", "8", "-ac", "1", "-ar", "44100", "-b:a", "128k", out)
        if media_secs(out) < 1.9:
            return None
        sid = ((ctx.get("series") or {}).get("id")) or "series"
        pth = storage_upload(f"{sid}/voice_ref/{hashlib.sha1(key.encode()).hexdigest()[:12]}.mp3", out, "audio/mpeg")
        _MS_VOICE[key] = pth
        return storage_signed_url("takes", pth, 7200)
    except Exception as ex:
        log(f"{name} 목소리 참고 소리 실패(목소리 참고 없이 진행): {ex}")
        return None
    finally:
        shutil.rmtree(work, ignore_errors=True)


def ms_body(t, ctx, cut, gen, res):
    """멀티샷 생성 요청 → (body, 참고 사진 주소들). 레퍼런스 업로드 순서 그대로 Image 1..n, 말하는 인물 목소리 Audio 1..n."""
    st = cut.get("staging") or {}
    ep = cut["episode_id"]
    g = {k: st.get(k) for k in ("references", "cast", "ref_notes", "shots", "location", "screen_direction", "lighting", "ambience", "rules_extra", "hold_end")}
    g["references"] = list(st.get("references") or cut.get("reference_names") or [])
    imgs, missing, kept, textonly = [], [], [], []
    for n in g["references"]:
        b = bible_entry(ctx, n) or {}
        pths = b.get("images") or []
        if not pths and b.get("same_as"):
            pths = (bible_entry(ctx, b["same_as"]) or {}).get("images") or []
        if not pths:
            if b.get("category") == "character":
                missing.append(n)
            else:   # 사진 없는 장소·소품은 참고 사진에서 빼고 글(장소·소품 묘사)로만
                textonly.append(n)
            continue
        kept.append(n)
        imgs.append(storage_signed_url("bible", pths[0], 7200))
    g["references"] = kept
    if textonly:
        extra = "; ".join(f"{n}: {(g.get('ref_notes') or {}).get(n) or ((bible_entry(ctx, n) or {}).get('prompt_en') or '')[:200]}" for n in textonly)
        g["location"] = ((g.get("location") or "").rstrip(". ") + ". Also in the scene (no reference image): " + extra).strip(". ")
    if missing:
        raise RuntimeError(f"{cut['code']}: 바이블 사진이 없는 참고 항목({', '.join(missing)}). 바이블에서 사진을 만든 뒤 다시 승인해 주세요")
    prev_url = None
    if st.get("connect_prev"):
        allc = sorted([x for x in rpc("agent_list_cuts", p_token=TOKEN, p_episode=ep, p_scene=None) or [] if x.get("status") != "cancelled"],
                      key=lambda x: (x["scene_no"], x["cut_no"]))
        i = next((j for j, x in enumerate(allc) if x["id"] == cut["id"]), 0)
        pc = allc[i - 1] if i > 0 else None
        if pc and not pc.get("best_take_id") and pc.get("status") in ("approved", "generating", "reviewing") and waited(t) < 40 * 60:
            raise Retry(300, f"앞 생성 {pc.get('code')}이 끝나면 그 마지막 프레임에서 이어 시작합니다")
        if pc and pc.get("best_take_id"):
            ptk = rpc("agent_get_take", p_token=TOKEN, p_id=pc["best_take_id"])
            src = take_source(pc["best_take_id"], ptk)
            lastjpg = os.path.join(HOME, "work", f"mslast_{pc['id']}.jpg")
            ff("-sseof", "-0.1", "-i", src, "-frames:v", "1", "-q:v", "2", lastjpg)
            sid = ((ctx.get("series") or {}).get("id")) or "series"
            pth = storage_upload(f"{sid}/chain/{pc['id']}_{uuid.uuid4().hex[:6]}.jpg", lastjpg, "image/jpeg")
            prev_url = storage_signed_url("takes", pth, 7200)
    names, auds = [], []
    for n in (st.get("voices") or [])[:3]:
        u = ms_voice_ref(ctx, ep, n)
        if u:
            names.append(n)
            auds.append(u)
    cur = cut.get("prompt") or ""
    owner_edit = bool(cur) and st.get("auto_prompt") and hashlib.sha1(cur.encode()).hexdigest()[:16] != st.get("auto_prompt")
    if owner_edit or not g.get("shots"):   # 대표가 영문 프롬프트를 직접 고쳤으면 그대로(참고 사진·목소리만 붙임)
        prompt = cur
        progress(f"{cut['code']} 대표가 고친 영문 프롬프트 그대로 생성")
    else:
        prompt = ms_prompt(ctx, g, names, prev_frame=bool(prev_url))
        if prompt != cur:   # 실제로 들어간 프롬프트(목소리·앞 프레임 반영)를 남긴다 — 생성 리스트의 '영문 프롬프트'
            try:
                rpc("agent_update_cut", p_token=TOKEN, p_id=cut["id"], p={"prompt": prompt, "staging": {**st, "auto_prompt": hashlib.sha1(prompt.encode()).hexdigest()[:16]}})
            except Exception as ex:
                log(f"프롬프트 기록 실패: {ex}")
    urls = imgs[:8] + ([prev_url] if prev_url else [])
    body = {"prompt": prompt, "duration": max(4, min(30, int(cut["seconds"]))), "resolution": res, "generate_audio": True,
            "aspect_ratio": gen.get("aspect_ratio", "9:16"), "image_urls": urls}
    if auds:
        body["audio_urls"] = auds
    progress(f"{cut['code']} 참고 사진 {len(urls)}장 · 목소리 {len(auds)}개 · {body['duration']}초 · 샷 {len(g.get('shots') or [])}개")
    return body, urls



# ================= 늘어짐 주의 · 말투 · 20화 흐름(대표 결정 12/7) =================
# 한 화 목표 길이(시리즈 설정, 기본 2분)를 지키며 늘어지지 않게: 3~5초마다 대사·반응·제스처·구도·무빙 중 하나가 바뀐다.
# 말투는 시리즈 설정(speech_rules) — 《한국왔더니 아이돌?!》만. 감동적인 말은 내레이션.
SERIES_X = {}


def series_extra(ctx):
    sid = ((ctx or {}).get("series") or {}).get("id")
    if not sid:
        return {}
    got = SERIES_X.get(sid)
    if got and time.time() - got[0] < 300:
        return got[1]
    try:
        x = rpc("agent_series_extra", p_token=TOKEN, p_series=sid) or {}
    except Exception as ex:
        log(f"시리즈 설정 읽기 실패: {ex}")
        x = {}
    SERIES_X[sid] = (time.time(), x)
    return x


def speech_block(ctx):
    r = (series_extra(ctx).get("speech_rules") or "").strip()
    return ("\n\n" + r) if r else ""


def target_secs(ctx):
    try:
        return max(30, int(series_extra(ctx).get("target_seconds") or 120))
    except Exception:
        return 120


def ensure_arc(ctx, ep=None):
    """20화(시리즈 전체) 흐름 요약 — 한 번 만들어 두고 작가실·감독이 매 화 참고한다."""
    x = series_extra(ctx)
    if x.get("arc_summary"):
        return x["arc_summary"]
    sid = (ctx.get("series") or {}).get("id")
    eps = rpc("agent_series_scripts", p_token=TOKEN, p_series=sid) or []
    body = "\n\n".join(f"===== {e.get('number')}화 「{e.get('title') or ''}」 =====\n{(e.get('content') or '')[:7000]}" for e in eps if e.get("content"))
    if not body:
        return ""
    progress(f"작가실이 {len(eps)}화 전체 대본을 읽고 시리즈 흐름을 정리하는 중(처음 한 번)")
    text, _ = claude(setting(ctx, "generation", "claude_writer", "claude-opus-5-5"),
                     "너는 드라마 작가실 메인 작가다. 시리즈 전체 대본을 읽고, 매 화를 다듬을 때 옆에 두고 볼 '시리즈 흐름 노트'를 쓴다. 한국어, 3,000자 이내.",
                     f"""아래 전체 대본을 읽고 다음을 정리해 주세요.
1) 화별 한 줄 요약(1화~끝)
2) 주인공들 관계·감정선이 화마다 어떻게 변하는지(전환점이 되는 화 표시)
3) 복선과 회수(어느 화에서 깔고 어느 화에서 터지는지)
4) 인물별 말버릇·말투의 결(장난의 방식, 진지해지는 순간)
5) 늘어지기 쉬운 곳과 더 풍성하게 만들 수 있는 곳(대사·반응·제스처로)

{body}""", max_tokens=6000, stage="script_revision", episode_id=ep, note="시리즈 흐름 노트(20화 읽기)")
    arc = (text or "").strip()[:6000]
    if arc:
        rpc("agent_series_set_arc", p_token=TOKEN, p_series=sid, p_text=arc)
        SERIES_X.pop(sid, None)
    return arc


def replace_scene(content, no, new_text):
    content = normalize_scene_heads(content)
    marks = list(SCENE_HEAD.finditer(content))
    for i, m in enumerate(marks):
        if int(m.group(1)) == no:
            end = marks[i + 1].start() if i + 1 < len(marks) else len(content)
            tail = "\n\n" if i + 1 < len(marks) else "\n"
            return content[:m.start()] + new_text.strip() + tail + content[end:].lstrip("\n")
    return content


def pacing_pass(ctx, ep, draft, vid, auto):
    """늘어짐 주의: 늘어지거나 비어 보이는 씬을 고친 안. auto면 바로 반영한 새 정리본을 돌려준다."""
    e = ctx.get("episode") or {}
    target = target_secs(ctx)
    arc = ""
    try:
        arc = ensure_arc(ctx, ep)
    except Exception as ex:
        log(f"시리즈 흐름 노트 실패(없이 진행): {ex}")
    system = f"""너는 숏폼 드라마 작가실의 '늘어짐 담당'이다. 정리본을 영상으로 만들었을 때 늘어지는 곳을 찾아 고친 씬을 낸다.
[목표] 한 화 영상 길이 약 {target}초(±10%). 넘치면 군더더기를 덜고, 비면 채운다. 길이를 늘리려고 장면을 추가하지 않는다.
[늘어짐 기준] 3~5초 안에 아무것도 바뀌지 않는 구간 — 대사 없이 걷기·바라보기만 이어짐, 같은 감정 반복, 씬 끝에서 오래 머묾, 한 줄 대사 뒤 긴 공백.
[고치는 법] 3~5초마다 하나: 짧은 대사·받아치기 / 상대 반응(표정·한마디) / 손·소품 제스처 / 구도·카메라 변화(지문으로 '구도:' '무빙:').
- 원고의 대사는 한 글자도 바꾸거나 지우지 않는다(그대로 둔다). 새 대사는 짧게(한 줄 20자 이내), 이야기 흐름·사건·순서는 그대로.
- 감동적인 말(속마음·고백·다짐·회상)을 새로 넣을 때는 '내레이션(인물): …' 줄로 쓴다(화면의 입은 움직이지 않는 장면 위로 흐른다).
- 씬 머리 줄(S#번호 | 시간 | 장소 …)과 '등장:' 줄은 그대로 둔다. 고친 씬만 낸다(문제없는 씬은 내지 않는다).
- reason: 대표가 읽을 한 줄(어디가 왜 늘어지는지, 무엇을 넣거나 덜었는지).{speech_block(ctx)}

[시리즈 흐름 노트 — 앞뒤 화와 어긋나지 않게]
{arc[:5000] or '(없음)'}

답은 <json>{{"est_seconds_before": 0, "est_seconds_after": 0, "scenes": [{{"scene_no": 1, "reason": "", "new_text": "S#1 | … 씬 전체 고친 글"}}]}}</json>"""
    progress(f"작가실이 {e.get('number')}화 늘어지는 곳을 찾는 중(목표 {target}초)")
    text, _ = claude(setting(ctx, "generation", "claude_writer", "claude-opus-5-5"), system,
                     f"{e.get('number')}화 「{e.get('title') or ''}」 정리본:\n\n{draft}", max_tokens=24000, stage="script_revision", episode_id=ep, note="늘어짐 주의")
    d = safe_json(text)
    cur = {n: b for n, _, b in split_scenes(draft)}
    out, applied = draft, 0
    for s in d.get("scenes") or []:
        try:
            no = int(s.get("scene_no"))
        except Exception:
            continue
        new = (s.get("new_text") or "").strip()
        old = cur.get(no)
        if not new or not old or new == old.strip():
            continue
        kept, lost = dlg_kept(old, new)
        if kept < 0.95:   # 원고 대사를 지웠거나 바꾼 안은 쓰지 않는다
            log(f"늘어짐 주의 S#{no}: 원래 대사 {len(lost)}줄이 빠져 버림")
            continue
        rpc("agent_add_pacing", p_token=TOKEN, p={"episode_id": ep, "script_version_id": vid, "scene_no": no, "current_text": old, "proposed_text": new,
                                                   "reason": (s.get("reason") or "늘어짐 주의")[:500], "auto": bool(auto)})
        if auto:
            out = replace_scene(out, no, new)
        applied += 1
    return out, applied, d.get("est_seconds_after") or d.get("est_seconds_before")


def narration_make(ep, nid, speaker, text, emotion=""):
    """내레이션 한 줄 → ElevenLabs(바이블 목소리) → takes 저장소. (path, 초)"""
    ctx = rpc("agent_context", p_token=TOKEN, p_episode=ep)
    gen = (ctx.get("settings") or {}).get("generation") or {}
    temp = False
    try:
        vid, vname = clone_voice(ep, speaker)
    except Exception as ex:
        log(f"영상 목소리 복제 실패: {ex}")
        vid, vname = None, None
    if not vid:
        vid, vname = voice_for(ctx, speaker)
    if not vid:
        vid, vname = recommend_voice(ctx, speaker)
        temp = True
    if not vid:
        raise RuntimeError("이 인물의 목소리를 찾지 못했습니다(바이블 목소리 또는 ElevenLabs 연결 확인)")
    tags = ""
    if emotion:
        try:
            out, _ = claude(setting(ctx, "generation", "claude_reviewer", "claude-sonnet-5-5"), NARR_TAG_SYS,
                            f"인물: {speaker}\n대사: {text}\n감정·말투: {emotion}", max_tokens=300, stage="audio", episode_id=ep, note="내레이션 감정 태그")
            got = (pick_tag(out, "tags") or out or "").strip()
            if re.fullmatch(r"(\[[a-z][a-z \-]{1,24}\]\s*){1,4}", got):
                tags = re.sub(r"\s+", " ", got)
        except Exception as ex:
            log(f"내레이션 감정 태그 실패(태그 없이 만듦): {ex}")
    model = gen.get("tts_model") or "eleven_v3"
    audio = tts_line(vid, text, tags, model)
    sid = ((ctx.get("series") or {}).get("id")) or "series"
    enum = int((ctx.get("episode") or {}).get("number") or 0)
    local = os.path.join(HOME, "work", f"nb_{nid}.mp3")
    os.makedirs(os.path.dirname(local), exist_ok=True)
    with open(local, "wb") as f:
        f.write(audio)
    secs = round(media_secs(local), 2)
    path = storage_upload(f"{sid}/E{enum:02d}/narration/{nid[:8]}_{uuid.uuid4().hex[:6]}.mp3", local, "audio/mpeg")
    os.remove(local)
    log_cost("audio", "elevenlabs", model, {"characters": len(text)}, episode_id=ep, outcome="success", note="내레이션")
    rpc("agent_narration_set", p_token=TOKEN, p_id=nid, p={"status": "done", "path": path, "seconds": secs, "voice": vname, "voice_temp": temp, "tags": tags, "error": None})
    return path, secs



# ================= 자동 실행(대표 결정 12/4): "어디서부터 어디까지" 구간을 예산 안에서 알아서 이어 간다 =================
# 0 대본 → 1 바이블 소재 → 2 프롬프트(생성·샷 리스트) → 3 영상 → 4 타임라인 → 5 결과물.
# 대표 확인이 꼭 필요한 것(대본 흐름 제안, 두 번 실패, 예산 한도, 인물 시트 실패)만 멈추고 홈 '오늘 할 일'에 올린다. 나머지는 계속 간다.
AUTO_STAGES = ["대본", "바이블 소재", "프롬프트", "영상", "타임라인", "결과물"]
AUTO_TICK = 45


def auto_wait(kind, text, cut_id=None, scenes=None):
    return {"kind": kind, "text": text[:300], "cut_id": cut_id, **({"scenes": scenes} if scenes else {})}


def auto_needed_chars(ctx):
    """이 화 대본에 나오는 인물(단계 이름 포함) 바이블 항목."""
    content = (ctx.get("script") or {}).get("content") or ""
    out = []
    for b in ctx.get("bible") or []:
        if b.get("category") != "character":
            continue
        n, root, stg = b.get("name") or "", b.get("same_as"), b.get("stage")
        hit = n in content
        if root and stg:
            hit = hit or f"{root}({stg})" in content or f"{root} ({stg})" in content or f"{root}{stg}" in content
        if hit:
            out.append(b)
    return out


def auto_s0_script(run, ep, st, es, ctx):
    """대본 단계: 이번 실행에서 작가실이 한 번 정리(말투·늘어짐 주의 자동 반영 포함)한 뒤 그 정리본을 확정한다.
    흐름 변경 제안이 있으면 멈추고, 대표가 정하면 작가실이 그 결정을 넣어 다시 정리한다."""
    busy = any(t["kind"] == "writers_room" for t in st.get("tasks") or [])
    if st.get("proposals"):
        if not busy:
            es["wr"] = False   # 대표가 정하면 다시 정리(승인한 흐름 변경 반영)
        return False, auto_wait("proposal", f"{ep['number']}화 대본 흐름 변경 제안 {st['proposals']}건 — 정해 주시면 작가실이 반영해 확정하고 이어 갑니다")
    if not es.get("wr"):
        es["wr"], es["wr_conf"], es["wr_at"] = True, st.get("confirmed_no") or 0, time.time()
        if not busy:
            rpc("agent_add_task", p_token=TOKEN, p={"kind": "writers_room", "episode_id": ep["id"], "payload": {"auto_run": run["id"]}})
        return False, None
    if busy:
        return False, None
    if st.get("draft_id"):
        no = rpc("agent_auto_confirm", p_token=TOKEN, p_run=run["id"], p_id=st["draft_id"])
        return True, f"{ep['number']}화 정리본 v{no} 확정(말투·늘어짐 주의 반영)"
    if (st.get("confirmed_no") or 0) > es.get("wr_conf", 0):
        return True, f"{ep['number']}화 대본 v{st['confirmed_no']} 확정"
    return False, auto_wait("fail", f"{ep['number']}화 작가실 다듬기가 끝났는데 다듬은 대본이 없습니다 — 대본 탭에서 확인해 주세요")


def auto_s1_bible(run, ep, st, es, ctx):
    if not ctx.get("script"):
        return False, auto_wait("script", f"{ep['number']}화 확정된 대본이 없습니다 — 대본을 확정하거나 '대본부터'로 시작해 주세요")
    sid = (ctx.get("series") or {}).get("id")
    # 대표 결정 12/9: 바이블에 인물이 없으면(새 시리즈) 작가실이 대본에서 인물·장소·소품을 찾고 → 찾은 인물 적용 → 인물 사진까지 이어 간다.
    # 대본에서 찾은 인물이 적용 대기로만 있으면 적용하고 사진을 만든다(대표가 직접 쓴 수정안은 건드리지 않음).
    if sid and not es.get("chars_ok"):
        ov = rpc("agent_bible_overview", p_token=TOKEN, p_series=sid, p_episode=ep["id"]) or {}
        chars = [e for e in ov.get("entries") or [] if e.get("category") == "character"]
        log_ = lambda m: rpc("agent_auto_update", p_token=TOKEN, p_id=run["id"], p={"log": m})
        if not chars:
            if not es.get("ext_at"):
                rpc("agent_add_task", p_token=TOKEN, p={"kind": "bible_extract", "series_id": sid, "payload": {"series_id": sid, "then_cast": True, "auto_run": run["id"]}})
                es["ext_at"], es["cast_at"], es["cast_tries"] = time.time(), time.time(), 1
                log_(f"{ep['number']}화: 바이블에 인물이 없어 작가실이 대본에서 인물·장소·소품을 찾습니다(찾은 인물 적용 → 인물 사진까지)")
                return False, None
            if time.time() - es["ext_at"] < 20 * 60:
                return False, None
            return False, auto_wait("bible", f"{ep['number']}화 대본에서 인물을 찾지 못했습니다 — 바이블에서 인물을 넣거나 '필요한 인물·장소·소품 찾기'를 다시 눌러 주세요")
        if any(not c.get("description") for c in chars) and not es.get("applied"):
            es["applied"] = True
            n = rpc("agent_bible_apply_extracted_chars", p_token=TOKEN, p_series=sid) or 0
            if n:
                rpc("agent_add_task", p_token=TOKEN, p={"kind": "gpt_cast", "payload": {"series_id": sid, "since": datetime.utcnow().isoformat() + "Z"}})
                es["cast_at"], es["cast_tries"] = time.time(), 1
                log_(f"{ep['number']}화: 대본에서 찾은 인물 {n}명 적용 → 인물 사진 만들기 시작")
                return False, None
        es["chars_ok"] = True
    missing = [b for b in auto_needed_chars(ctx) if not (b.get("images") or []) and (b.get("photo_source") or "auto") != "upload"]
    if not missing:
        # 대표 결정(12/15): 소품(과 대표가 사진을 켠 장소·배경)도 GPT 사진을 만든 뒤 연출로 — 감독이 그 사진을 참고로 넣는다. 15분 넘게 안 되면 묘사로 이어 간다
        content = (ctx.get("script") or {}).get("content") or ""
        props = [b for b in ctx.get("bible") or [] if b.get("category") in ("prop", "location", "background") and b.get("essential")
                 and not b.get("images") and b.get("entry_id") and len(b.get("name") or "") >= 2 and b["name"] in content]
        if props and not es.get("props_at"):
            rpc("agent_add_task", p_token=TOKEN, p={"kind": "gpt_cast", "payload": {"series_id": sid, "since": datetime.utcnow().isoformat() + "Z"}})
            es["props_at"] = time.time()
            rpc("agent_auto_update", p_token=TOKEN, p_id=run["id"], p={"log": f"{ep['number']}화 소품·장소 사진 {len(props)}개를 GPT로 만드는 중(" + ", ".join(b["name"] for b in props[:6]) + ")"})
            return False, None
        if props and time.time() - es["props_at"] < 15 * 60:
            return False, None
        return True, f"{ep['number']}화 인물 시트 준비됨" + (f" · 소품·장소 사진 {len(props)}개는 못 만들어 묘사로" if props else "")
    names = ", ".join(b["name"] for b in missing[:6])
    if len(missing) < es.get("miss_n", 10 ** 6) and es.get("cast_at"):
        es["cast_at"] = time.time()   # 사진이 한 명씩 들어오는 중이면 기다리는 시간을 다시 잰다(인물이 많을 때 중복 사슬 방지)
    es["miss_n"] = len(missing)
    started = es.get("cast_at") or 0
    if time.time() - started < 25 * 60:
        return False, None
    if es.get("cast_tries", 0) >= 2:
        return False, auto_wait("bible", f"인물 시트를 만들지 못했습니다: {names} — 바이블에서 한 줄 보완 후 다시 만들어 주세요")
    sid = (ctx.get("series") or {}).get("id")
    rpc("agent_add_task", p_token=TOKEN, p={"kind": "gpt_cast", "payload": {"series_id": sid, "since": datetime.utcnow().isoformat() + "Z"}})
    es["cast_at"], es["cast_tries"] = time.time(), es.get("cast_tries", 0) + 1
    return False, None


def auto_s2_prompt(run, ep, st, es, ctx):
    script = ctx.get("script")
    if not script:
        return False, auto_wait("script", f"{ep['number']}화 확정된 대본이 없습니다")
    scenes = [n for n, _, _ in split_scenes(script["content"]) if n]
    if not es.get("redesign_checked"):
        es["redesign_checked"] = True
        cur_body = {n: re.sub(r"\s", "", b) for n, _, b in split_scenes(script["content"]) if n}
        old_vers = {}
        for c in st.get("cuts") or []:
            if c.get("ms") and c.get("script_version_id") and c["script_version_id"] != st.get("confirmed_id"):
                old_vers.setdefault(c["script_version_id"], set()).add(c["scene_no"])
        changed = set()
        for v, nos in old_vers.items():
            try:
                old = (rpc("agent_context", p_token=TOKEN, p_episode=ep["id"], p_version=v) or {}).get("script") or {}
                ob = {n: re.sub(r"\s", "", b) for n, _, b in split_scenes(old.get("content") or "") if n}
            except Exception:
                ob = {}
            changed |= {n for n in nos if ob.get(n) != cur_body.get(n)}
        changed |= {c["scene_no"] for c in st.get("cuts") or [] if c.get("ms") and c["scene_no"] not in cur_body}
        # 한 화 목표 길이를 크게 넘는 예전 설계(예: 3분 설계 → 목표 2분)면 예전 대본으로 짠 씬은 모두 다시 짠다
        ms_old = [c for c in st.get("cuts") or [] if c.get("ms")]
        if ms_old and sum(float(c.get("seconds") or 0) for c in ms_old) > target_secs(ctx) * 1.2:
            changed |= {c["scene_no"] for c in ms_old if c.get("script_version_id") != st.get("confirmed_id")}
        if changed:
            n = rpc("agent_auto_redesign", p_token=TOKEN, p_run=run["id"], p_episode=ep["id"], p_scenes=sorted(changed)) or 0
            st = rpc("agent_auto_state", p_token=TOKEN, p_episode=ep["id"]) or st
            es["redesigned"] = sorted(changed)
            rpc("agent_auto_update", p_token=TOKEN, p_id=run["id"], p={"log": f"{ep['number']}화 대본이 바뀐 씬 S#{', S#'.join(map(str, sorted(changed)))} 다시 설계(예전 생성 {n}개 보관)"})
    have = {c["scene_no"] for c in st.get("cuts") or [] if c.get("ms")}
    missing = [n for n in scenes if n not in have]
    if not missing:
        return True, f"{ep['number']}화 생성 리스트 {sum(1 for c in st['cuts'] if c.get('ms'))}개"
    if any(t["kind"] == "director" and not t.get("cut_id") for t in st.get("tasks") or []):
        return False, None
    if es.get("dir_tries", 0) >= 2:
        # 어디서 보라고만 하지 말고 원인과 해결 버튼을 같이(대표 지적 12/22): 홈·제작 탭에 '이 씬 다시 설계' 버튼이 뜬다
        return False, auto_wait("design", f"{ep['number']}화 S#{', S#'.join(map(str, missing[:6]))} 생성 리스트를 두 번 시도했지만 만들지 못했습니다(감독 답이 잘리거나 형식이 깨짐). "
                                          f"'다시 설계'를 누르면 감독이 이 씬만 다시 짜고 자동 진행이 이어집니다", scenes=missing)
    rpc("agent_add_task", p_token=TOKEN, p={"kind": "director", "episode_id": ep["id"], "payload": {"scenes": missing, "auto_run": run["id"]}})
    es["dir_tries"] = es.get("dir_tries", 0) + 1
    return False, None


def auto_s3_video(run, ep, st, es, ctx, money):
    if not es.get("bgm_req") and not any(t2["kind"] in ("bgm_plan", "bgm_make") for t2 in st.get("tasks") or []) \
            and not (rpc("agent_bgm_cues", p_token=TOKEN, p_episode=ep["id"]) or []):
        rpc("agent_add_task", p_token=TOKEN, p={"kind": "bgm_plan", "episode_id": ep["id"], "payload": {"then_make": True}})   # 영상과 함께 음악도 준비
        es["bgm_req"] = time.time()
    cuts = [c for c in st.get("cuts") or [] if c.get("ms") and not c.get("auto_skip")]
    pending = [c for c in cuts if not c.get("best_take_id")]
    if not pending:
        return True, f"{ep['number']}화 영상 {len(cuts)}개 완성"
    gen_busy = {t["cut_id"] for t in st.get("tasks") or [] if t["kind"] in ("generate", "director") and t.get("cut_id")}
    rate = money["rate"]

    def usd_of(c):   # 저장된 예상(예전 단가일 수 있음) 대신 지금 단가로 다시 계산한다. 쇼트 방식은 ref 단가
        try:
            u = est_cut_usd(ctx, float(c.get("seconds") or 0), c.get("reference_names") or ["ref"], first=False)
        except Exception:
            u = None
        return max(float(u or 0), float(c.get("est_usd") or 0))
    # 만들고 있는 생성의 비용은 끝나야 기록되므로, 예산을 볼 때 미리 더해 둔다(예산을 넘겨 맡기던 문제)
    money["inflight"] += sum(usd_of(c) * rate for c in pending if c["id"] in gen_busy or c["status"] in ("approved", "generating"))
    waits = []
    for c in pending:
        est = usd_of(c) * rate
        if c["id"] in gen_busy or c["status"] in ("approved", "generating"):
            continue
        fixed = es.setdefault("fixed", {})
        ver = int((c.get("staging") or {}).get("version") or 1)
        if c["status"] == "failed" and c["id"] in fixed and ver > fixed[c["id"]]:
            c = {**c, "status": "designed"}   # 감독 보완이 끝난 실패 컷: 한 번 더 만든다
        elif c["status"] == "failed":
            if c["id"] in fixed:
                waits.append(auto_wait("twice", f"{c['code']} 두 번 실패 — {(c.get('last_error') or '원인 미상')[:120]}", c["id"]))
                continue
            rpc("agent_update_cut", p_token=TOKEN, p_id=c["id"], p={"fix_request":
                f"자동 보완: 생성이 실패했다({(c.get('last_error') or '원인 미상')[:160]}). 안전 검사였다면 몸·피부·손이 몸에 닿는 인서트·낮은 각도 등 오해받을 표현을 중립적으로 바꾼다. 이야기·대사·길이·축은 그대로."})
            rpc("agent_add_task", p_token=TOKEN, p={"kind": "director", "episode_id": ep["id"], "cut_id": c["id"], "payload": {"cut_id": c["id"], "auto_run": run["id"]}})
            fixed[c["id"]] = ver
            gen_busy.add(c["id"])
            continue
        if c["status"] in ("designed", "failed"):
            if money["spent"] + money["inflight"] + est > run["budget_krw"]:
                waits.append(auto_wait("budget", f"예산 한도 ₩{run['budget_krw']:,} — 다음 생성({c['code']}, 약 ₩{int(est):,})을 만들면 넘습니다"))
                break
            gn = es.setdefault("gen_n", {})   # 같은 컷을 계속 맡기기만 하고 실패하는 고리 막기(12/11: 1,000번 넘게 되풀이)
            if gn.get(c["id"], 0) >= 3:
                waits.append(auto_wait("twice", f"{c['code']} 생성을 세 번 맡겼는데 영상이 안 나옵니다 — {(c.get('last_error') or '원인 미상')[:120]}", c["id"]))
                continue
            gn[c["id"]] = gn.get(c["id"], 0) + 1
            rpc("agent_auto_generate", p_token=TOKEN, p_run=run["id"], p_cut=c["id"], p_after_director=False)
            money["inflight"] += est
    moving = any(c["id"] in gen_busy or c["status"] in ("approved", "generating") for c in pending)
    if waits and not moving:
        return False, waits[0]
    es["waits_side"] = waits   # 진행은 계속하되 따로 알릴 것(예: 한 생성만 두 번 실패)
    return False, None


def speech_profile(src):
    """영상 소리의 0.05초 단위 크기로 '마지막 말소리가 끝나는 곳'과 '끝에서 말이 잘렸는가'를 잰다(받아쓰기 없이, 비용 없음).
    기준(12/7 1화 실측): 가장 큰 소리 - 18dB(최소 -36dB)를 넘으면 말소리. 가장 큰 소리가 -28dB보다 작으면 대사 없는 영상으로 본다.
    돌려주는 값: {"dur", "end"(마지막 말소리 끝, 초), "cut"(마지막 0.2초에도 말소리 → 말끝 잘림), "peak"} / 소리가 없으면 None"""
    try:
        r = subprocess.run([ffmpeg(), "-hide_banner", "-loglevel", "error", "-i", src, "-vn", "-ac", "1", "-ar", "16000", "-f", "s16le", "-"],
                           capture_output=True, timeout=180)
        raw = r.stdout
    except Exception as ex:
        log(f"말소리 측정 실패: {ex}")
        return None
    n = len(raw) // 2
    if n < 16000:
        return None
    import array
    a = array.array("h", raw[:n * 2])
    w = 800   # 0.05초
    db = []
    for i in range(0, n - w + 1, w):
        seg = a[i:i + w]
        ms = sum(x * x for x in seg) / w
        db.append(10 * math.log10(ms / (32768.0 ** 2) + 1e-12))
    if not db:
        return None
    peak = max(db)
    dur = n / 16000.0
    if peak < -28:
        return {"dur": dur, "end": None, "cut": False, "peak": peak}
    thr = max(peak - 18, -36)
    end = None
    for k in range(len(db) - 1, -1, -1):
        if db[k] > thr:
            end = round(min(dur, (k + 1) * 0.05), 2)
            break
    cut = max(db[-4:]) > thr
    return {"dur": dur, "end": end, "cut": cut, "peak": peak}


def auto_freeze_out(take, code=""):
    """영상 끝이 멈춘 화면이면 마지막으로 움직인 곳 + 0.5초에서 자른다(자를 필요 없으면 None).
    편집 탭의 '멈춘 끝 자동 찾기' 버튼과 똑같은 방식·기준(대표 결정 12/6: 자동과 수동을 하나로):
    끝 8초를 0.2초 간격·48×84 작은 화면으로 보고, 맨 끝 화면과의 평균 차이가 2.2를 넘는 마지막 순간 = 마지막 움직임.
    그 뒤로 1.3초 이상 멈춰 있으면 자른다."""
    pth = ((take or {}).get("files") or {}).get("preview")
    if not pth:
        log(f"멈춘 끝 찾기: {code} 미리보기 파일 없음")
        return None
    os.makedirs(os.path.join(HOME, "work"), exist_ok=True)
    work = os.path.join(HOME, "work", f"fz_{uuid.uuid4().hex[:6]}.mp4")
    W, H = 48, 84
    fsz = W * H * 3
    try:
        fetch_to(storage_signed_url("takes", pth, 900), work)
        dur = media_secs(work)
        if not dur or dur < 3:
            return None
        start = max(0.0, dur - 8.2)
        r = subprocess.run([ffmpeg(), "-hide_banner", "-loglevel", "error", "-ss", f"{start:.3f}", "-i", work, "-an",
                            "-vf", f"fps=5,scale={W}:{H}", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True, timeout=180)
        raw = r.stdout
        frames = [raw[i:i + fsz] for i in range(0, len(raw) - fsz + 1, fsz)]
        r2 = subprocess.run([ffmpeg(), "-hide_banner", "-loglevel", "error", "-sseof", "-0.1", "-i", work, "-an", "-frames:v", "1",
                             "-vf", f"scale={W}:{H}", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True, timeout=60)
        last = r2.stdout[:fsz] if len(r2.stdout) >= fsz else (frames[-1] if frames else None)
        if not frames or not last:
            return None

        def diff(a, b2):
            return sum(abs(x - y) for x, y in zip(a, b2)) / (W * H) / 3

        moved = None
        for k in range(len(frames) - 1, -1, -1):
            t = start + k * 0.2
            if t > dur - 0.25 or t <= max(2.0, dur - 8):
                continue
            if diff(frames[k], last) > 2.2:
                moved = t
                break
        if moved is not None and dur - moved >= 1.3:
            out = round(moved + 0.5, 2)
            # 화면은 멈춰도 말은 이어질 수 있다(12/7 1화: 말끝이 잘린 3곳) → 마지막 말소리가 끝난 뒤 0.35초까지는 남긴다
            sp = speech_profile(work)
            if sp and sp.get("end") and out < sp["end"] + 0.35:
                out = round(sp["end"] + 0.35, 2)
                if out >= dur - 0.3:
                    progress(f"{code} 끝 화면은 멈췄지만 {sp['end']:.1f}초까지 말소리가 있어 자르지 않음")
                    return None
                progress(f"{code} 끝 {dur - moved:.1f}초 멈춤 · 말소리가 {sp['end']:.1f}초까지 있어 {out}초에서 자름")
                return out
            progress(f"{code} 끝 {dur - moved:.1f}초 멈춤 → {out}초에서 자름")
            return out
        progress(f"{code} 끝 멈춤 없음({dur:.1f}초{f' · 마지막 움직임 {moved:.1f}초' if moved is not None else ''})")
        return None
    except Exception as ex:
        log(f"멈춘 끝 찾기 실패({code}): {ex}")
        progress(f"{code} 멈춘 끝 찾기 실패: {str(ex)[:120]}")
        return None
    finally:
        try:
            os.remove(work)
        except OSError:
            pass


def auto_subs(clip_id, staging, dur):
    shots = (staging or {}).get("shots") or []
    tot = sum(float(s.get("sec") or 0) for s in shots) or dur
    k, t0, out = dur / tot, 0.0, []
    for s in shots:
        ln = float(s.get("sec") or 0) * k
        lines = [d for d in s.get("dialogue") or [] if d.get("line")]
        if lines:
            span = max(0.6, (ln - 0.4) / len(lines))
            for i, d in enumerate(lines):
                out.append({"id": "s" + uuid.uuid4().hex[:7], "clip_id": clip_id, "rs": round(t0 + 0.3 + i * span, 3),
                            "re": round(min(dur, t0 + 0.3 + (i + 1) * span - 0.05), 3), "text": str(d["line"]).strip()})
        t0 += ln
    return out


def auto_s4_timeline(run, ep, st, es, ctx):
    cuts = [c for c in st.get("cuts") or [] if c.get("ms") and not c.get("auto_skip") and c.get("take")]
    if not cuts:
        return False, auto_wait("fail", f"{ep['number']}화 타임라인에 넣을 영상이 없습니다")
    key = hashlib.sha1(json.dumps([run["id"]] + [(c["id"], c["best_take_id"]) for c in cuts]).encode()).hexdigest()[:16]   # 실행마다 한 번은 새로 조립
    if (st.get("edit") or {}).get("auto_key") == key:
        return True, f"{ep['number']}화 타임라인 {len(cuts)}개"
    clips, subs, trims, kept, narr_todo = [], [], 0, 0, []
    for c in cuts:
        tk = c["take"]
        src = float(tk.get("seconds") or c.get("seconds") or 5)
        keep = ((st.get("edit") or {}).get("trims") or {}).get(tk["id"])
        cin = 0
        if keep and (float(keep.get("out") or src) < src - 0.05 or float(keep.get("in") or 0) > 0):   # 대표가 손으로 자른 것은 그대로
            cin, out = float(keep.get("in") or 0), float(keep.get("out") or src)
            kept += 1
        elif (c.get("staging") or {}).get("keep_full_end"):   # 대표가 '무료 손질 — 끝까지 쓰기'를 고른 컷(12/11)
            out = src
        else:
            out = auto_freeze_out(tk, c.get("code") or "")
            if out and out < src:
                trims += 1
            else:
                out = src
        cid = "c" + uuid.uuid4().hex[:7]
        clips.append({"id": cid, "cut_id": c["id"], "take_id": tk["id"], "in": cin, "out": out, "src_len": src, "gap": 0, "voice_offset": 0, "voice_gain": 1})
        subs += [s for s in auto_subs(cid, c.get("staging"), src) if cin <= s["rs"] < out]
        # 내레이션(감동적인 말): 그 샷 자리에 바이블 목소리로 만들어 내레이션 줄에, 자막도 함께
        shots = (c.get("staging") or {}).get("shots") or []
        tot = sum(float(x.get("sec") or 0) for x in shots) or src
        k, t0 = src / tot, 0.0
        for sh in shots:
            ln = float(sh.get("sec") or 0) * k
            for j, n in enumerate(sh.get("narration") or []):
                at_src = t0 + 0.3 + j * 0.2
                if not (cin <= at_src < out - 0.5) or not (n.get("text") or "").strip():
                    continue
                narr_todo.append({"clip_id": cid, "at": round(at_src - cin, 3), "speaker": n.get("speaker") or "", "text": n["text"].strip(), "emotion": n.get("emotion") or ""})
            t0 += ln
    vo = []
    if narr_todo:
        ids = rpc("agent_auto_narration", p_token=TOKEN, p_episode=ep["id"], p_items=[{k2: x[k2] for k2 in ("speaker", "text", "emotion")} for x in narr_todo]) or []
        for x, nid in zip(narr_todo, ids):
            try:
                progress(f"{ep['number']}화 내레이션 만드는 중 ({x['speaker']}) {len(vo) + 1}/{len(narr_todo)}")
                path, secs = narration_make(ep["id"], nid, x["speaker"], x["text"], x["emotion"])
                vo.append({"id": "v" + uuid.uuid4().hex[:7], "clip_id": x["clip_id"], "at": x["at"], "len": secs, "path": path, "text": x["text"],
                           "speaker": x["speaker"], "gain": 1, "nb": nid})
                cl = next(c2 for c2 in clips if c2["id"] == x["clip_id"])
                subs.append({"id": "s" + uuid.uuid4().hex[:7], "clip_id": x["clip_id"], "rs": round(cl["in"] + x["at"], 3),
                             "re": round(min(cl["out"], cl["in"] + x["at"] + secs), 3), "text": x["text"]})
            except Exception as ex:
                rpc("agent_narration_set", p_token=TOKEN, p_id=nid, p={"status": "failed", "error": str(ex)[:300]})
                log(f"자동 내레이션 실패: {ex}")
    # 감독 배경음악(12/11): 큐가 준비돼 있으면 씬 위치에 넣는다. 아직 없으면 설계·제작을 맡기고 최대 8분 기다렸다가, 그래도 없으면 음악 없이 조립(나중에 편집실에서 넣기)
    cues = rpc("agent_bgm_cues", p_token=TOKEN, p_episode=ep["id"]) or []
    if not cues and not es.get("bgm_req"):
        busy = any(t2["kind"] in ("bgm_plan", "bgm_make") for t2 in st.get("tasks") or [])
        if not busy:
            rpc("agent_add_task", p_token=TOKEN, p={"kind": "bgm_plan", "episode_id": ep["id"], "payload": {"then_make": True}})
        es["bgm_req"] = time.time()
        return False, None
    if es.get("bgm_req") and time.time() - es["bgm_req"] < 8 * 60 and (not cues or any(c.get("status") in ("planned", "making") for c in cues)):
        return False, None
    music = bgm_blocks(cues, clips, {c["id"]: int(c.get("scene_no") or 0) for c in cuts})
    intros = []
    try:   # 소개자막(12/15): 인물 첫 등장·시점 전환 — 실패해도 조립은 계속(편집실에서 다시 맡길 수 있음)
        progress(f"{ep['number']}화 소개자막 자리 잡는 중")
        byc = {c["id"]: c for c in cuts}
        intros = intro_plan_items(ep["id"], [{"clip_id": cl["id"], "dur": cl["out"] - cl["in"], **{k: byc[cl["cut_id"]].get(k) for k in ("code", "scene_no", "dialogue", "summary")}} for cl in clips])
    except Exception as ex:
        log(f"소개자막 자리 잡기 실패(조립은 계속): {ex}")
    tl = {"clips": clips, "music": music, "subs": subs, "vo": vo, "intros": intros, "settings": {"auto_key": key, "auto_run": run["id"]}}
    rpc("agent_auto_timeline", p_token=TOKEN, p_run=run["id"], p_episode=ep["id"], p_timeline=tl, p_render=False)
    return True, f"{ep['number']}화 타임라인 조립 · 생성 {len(clips)}개 · {sum(c['out'] - c['in'] for c in clips):.0f}초" + (f" · 멈춘 끝 {trims}곳 잘라냄" if trims else "") + (f" · 대표가 자른 {kept}곳 유지" if kept else "") + (f" · 내레이션 {len(vo)}줄" if vo else "") + (f" · 소개자막 {len(intros)}개" if intros else "")


def auto_s5_render(run, ep, st, es, ctx):
    edit, r = st.get("edit") or {}, st.get("render") or {}
    if not edit.get("clips"):
        return False, auto_wait("fail", f"{ep['number']}화 타임라인이 비어 있습니다")
    if r and r.get("rev") == edit.get("rev"):
        if r.get("status") == "done":
            return True, f"{ep['number']}화 결과물 완성"
        if r.get("status") == "failed":
            if es.get("render_tries", 0) >= 2:
                return False, auto_wait("fail", f"{ep['number']}화 결과물 만들기 실패 — {(r.get('error') or '')[:150]}")
        else:
            return False, None
    rpc("agent_auto_timeline", p_token=TOKEN, p_run=run["id"], p_episode=ep["id"], p_timeline=None, p_render=True)
    es["render_tries"] = es.get("render_tries", 0) + 1
    return False, None


@task("auto_run")
def t_auto_run(t):
    rid = (t.get("payload") or {}).get("run_id")
    run = rpc("agent_auto_get", p_token=TOKEN, p_id=rid)
    if not run or run.get("status") in ("done", "stopped"):
        return "자동 실행이 끝났거나 멈췄습니다"
    if run.get("status") == "paused":
        return "일시정지 — 다시 시작하면 이어 갑니다"
    state = run.get("state") or {}
    money = {"spent": float(run.get("spent") or 0), "inflight": 0.0, "rate": float(run.get("krw_per_usd") or 1350)}
    fns = [auto_s0_script, auto_s1_bible, auto_s2_prompt, auto_s3_video, auto_s4_timeline, auto_s5_render]
    logs, cur_msg, all_done = [], "", True
    for ep in run.get("episodes") or []:
        es = state.get(ep["id"]) or {"stage": run["from_stage"]}
        if es.get("done"):
            continue
        all_done = False
        st = rpc("agent_auto_state", p_token=TOKEN, p_episode=ep["id"]) or {}
        ctx = None
        es["waiting"] = None
        while es["stage"] <= run["to_stage"]:
            if es["stage"] in (0, 1, 2) and ctx is None:
                ctx = rpc("agent_context", p_token=TOKEN, p_episode=ep["id"], p_version=None) or {}
            fn = fns[es["stage"]]
            ok, msg = fn(run, ep, st, es, ctx, money) if es["stage"] == 3 else fn(run, ep, st, es, ctx)
            if ok:
                logs.append(f"{AUTO_STAGES[es['stage']]} ✓ {msg}")
                es["stage"] += 1
                st = rpc("agent_auto_state", p_token=TOKEN, p_episode=ep["id"]) or st
                continue
            if isinstance(msg, dict):
                es["waiting"] = msg
                cur_msg = msg["text"]
            else:
                cur_msg = f"{ep['number']}화 {AUTO_STAGES[es['stage']]} 진행 중"
            break
        else:
            es["done"], es["waiting"] = True, None
            logs.append(f"{ep['number']}화 {AUTO_STAGES[run['to_stage']]}까지 끝")
        state[ep["id"]] = es
        if not es.get("done"):
            break   # 화는 차례대로 하나씩(비용·연결을 지키려고)
    upd = {"state": state, "spent_krw": int(money["spent"])}
    for m in logs:
        rpc("agent_auto_update", p_token=TOKEN, p_id=rid, p={**upd, "log": m})
    if all_done or all((state.get(e["id"]) or {}).get("done") for e in run.get("episodes") or []):
        rpc("agent_auto_update", p_token=TOKEN, p_id=rid, p={**upd, "status": "done", "log": f"자동 실행 끝 · 쓴 비용 ₩{int(money['spent']):,}"})
        eps = ", ".join(f"{e['number']}화" for e in run.get("episodes") or [])
        notify("자동 실행 완료", f"{eps} · {AUTO_STAGES[run['from_stage']]}부터 {AUTO_STAGES[run['to_stage']]}까지 · ₩{int(money['spent']):,}")
        return "자동 실행 완료"
    if not logs:
        rpc("agent_auto_update", p_token=TOKEN, p_id=rid, p=upd)
    waits = [es.get("waiting") for es in state.values() if isinstance(es, dict) and es.get("waiting")]
    if not waits:
        state.pop("_last_wait", None)
    if waits and waits[0]["kind"] != (run.get("state") or {}).get("_last_wait"):
        notify("자동 실행: 대표 확인 필요", waits[0]["text"], "warning")
        state["_last_wait"] = waits[0]["kind"]
        rpc("agent_auto_update", p_token=TOKEN, p_id=rid, p={"state": state})
    raise Retry(AUTO_TICK, cur_msg or "자동 진행 중")



VIDEO_REVIEW_RULES = """[영상감수자 — 영상을 만들기 전에 컷 설계(프롬프트)를 본다. 영상 생성 모델에서 의도대로 나오게 하는 것이 책임이다]
1) 한 컷은 한 장면·한 장소·하나의 연속 동작인가(장면 전환·시간 점프가 섞이면 안 됨). 길이 4~15초에 맞는 동작량인가.
2) 인물·장소 묘사가 바이블 고정 문장(영어 프롬프트)과 같은가, reference_names가 실제로 나오는 인물·장소와 맞는가.
3) 표정 변화가 2~3초마다 구체적으로(눈·입·눈썹) 적혔는가, 카메라는 한 가지 움직임(고정·천천히 밀기 등)인가.
4) 앞 컷과 이어지는 컷(continue_prev)이면 자세·위치·의상·소품이 이어지는가.
5) 글자·자막·로고·간판 글자를 요구하지 않는가, 생성 서비스가 거절할 표현(노출·폭력 과장·실존 인물 이름)이 없는가.
6) 프롬프트가 영어로 명확한가(대사는 한국어 원문 그대로 따옴표)."""


def script_review(t):
    """대본감수자: 원고 → 작가실 정리본(→ 컷 설계)이 씬 순서대로 빠짐없이 옮겨졌는지. 결과는 JSON으로 남겨 제작 탭이 보여 준다."""
    ep = t["episode_id"]
    ctx = rpc("agent_context", p_token=TOKEN, p_episode=ep)
    vers = rpc("agent_script_versions", p_token=TOKEN, p_episode=ep) or []
    orig = next((v for v in vers if (v.get("note") or "").startswith("원고") or v.get("version_no") is None), vers[0] if vers else None)
    conf = next((v for v in reversed(vers) if v.get("status") == "confirmed"), None)
    draft = conf or next((v for v in reversed(vers) if v is not orig and v.get("status") in ("draft", "proposed", "review")), None)
    if not orig or not draft or orig is draft:
        raise RuntimeError("대본 감수할 정리본이 없습니다. 먼저 대본 탭 '작가실의 다듬기'로 다듬은 대본을 만들어 주세요")
    # ① 기계 점검: 씬 번호가 1부터 빠짐·겹침 없이 이어지는가
    nos = [n for n, _, _ in split_scenes(draft["content"]) if n]
    mech = []
    if not nos:
        mech.append("정리본에 씬 머리(S#번호)가 없습니다")
    else:
        dup = sorted({n for n in nos if nos.count(n) > 1})
        gap = [n for n in range(1, max(nos) + 1) if n not in nos]
        if dup:
            mech.append("겹치는 씬 번호: " + ", ".join(f"S#{n}" for n in dup))
        if gap:
            mech.append("빠진 씬 번호: " + ", ".join(f"S#{n}" for n in gap))
        if nos != sorted(nos):
            mech.append("씬 번호가 순서대로가 아닙니다: " + " → ".join(f"S#{n}" for n in nos[:30]))
    cuts = rpc("agent_list_cuts", p_token=TOKEN, p_episode=ep) or []
    cut_view = [{k: c.get(k) for k in ("scene_no", "cut_no", "seconds", "dialogue", "summary", "staging", "continue_prev")} for c in cuts if c.get("status") != "cancelled"]
    try:
        plans = [x for x in (rpc("agent_scene_plans", p_token=TOKEN, p_episode=ep) or []) if x.get("plan")]
    except Exception:
        plans = []
    if cut_view:
        no_cut = [n for n in nos if not any(int(c["scene_no"] or 0) == n for c in cut_view)]
        if no_cut:
            mech.append("컷이 없는 씬: " + ", ".join(f"S#{n}" for n in no_cut))
    model = setting(ctx, "generation", "claude_reviewer", "claude-sonnet-5-5")
    system = role_lessons_block(ctx, "대본감수자").lstrip() + (guide(ctx, "대본감수자") or "너는 대본감수자다. 원고 → 작가실 정리본 → 컷 설계가 씬 순서대로 빠짐없이 옮겨졌는지 감수한다.") + """

[감독(제작자)과 함께 보는 것 — 컷 설계·씬 연출 계획이 있으면]
- 연결: 씬과 씬 사이(transition_in/out)가 대본 흐름에 맞게 자연스러운가, 같은 씬 안 컷들이 짤막하게 끊기지 않고 이어지는가
  (continue_prev, staging.connect, 4~6초 컷이 잘게 늘어서 있지 않은가, 대화가 컷마다 쪼개져 있지 않은가).
- 구도·방향: 대본 지문의 등장·퇴장·위치와 staging(구도·연출)·씬 계획(direction)이 맞는가, 같은 씬에서 두 인물의 좌우·빛 방향이 바뀌지 않는가.
- 이런 것은 who "감독", type "연결" 또는 "구도"로, fix에는 감독이 바로 고칠 수 있게 구체적으로(어느 컷을 어떻게 잇고 어떤 구도로).

[답 형식] 문제만 적는다. 감정선 보강으로 늘어난 지문·숨은 문제가 아니다. 대사는 글자 그대로여야 한다.
<json>{"verdict": "pass|fix", "summary": "대표용 한두 줄",
 "issues": [{"scene": "S#3", "type": "순서|누락|대사 변경|장소 구분|컷 누락|연결|구도|기타", "original": "원고(또는 정리본) 원문 짧게", "now": "지금 상태", "fix": "고칠 곳과 방법", "who": "작가실|감독|대표"}]}</json>"""
    user = ("[대표 원고]\n" + orig["content"][:40000] + "\n\n[작가실 정리본" + (" — 확정" if draft is conf else " — 확정 전") + "]\n" + draft["content"][:50000]
            + ("\n\n[컷 설계(씬·컷·대사·구도·조명·연출·연결)]\n" + json.dumps(cut_view, ensure_ascii=False)[:40000] if cut_view else "")
            + ("\n\n[감독의 씬 연출 계획]\n" + json.dumps(plans, ensure_ascii=False)[:15000] if plans else "")
            + ("\n\n[기계 점검에서 나온 것]\n" + "\n".join(mech) if mech else ""))
    progress(f"대본감수자가 원고·정리본{'·컷 설계' if cut_view else ''}를 씬 순서대로 대조하는 중")
    text, _ = claude(model, system, user, max_tokens=8000, stage="prompt_review", episode_id=ep, note="대본감수자: 원고·정리본 대조")
    r = safe_json(text) or {}
    issues = [i for i in (r.get("issues") or []) if isinstance(i, dict)][:40]
    for m in mech:
        issues.insert(0, {"scene": "", "type": "순서" if "번호" in m else "컷 누락", "original": "", "now": m, "fix": "", "who": "작가실" if "번호" in m or "머리" in m else "감독"})
    verdict = "pass" if not issues and r.get("verdict") != "fix" else "fix"
    out = {"verdict": verdict, "summary": r.get("summary") or ("문제 없음" if verdict == "pass" else f"확인할 것 {len(issues)}건"),
           "issues": issues, "scenes": len(nos), "cuts": len(cut_view), "draft_version": draft.get("version_no"), "confirmed": draft is conf,
           "at": datetime.now().isoformat(timespec="seconds")}
    notify(f"{(ctx.get('episode') or {}).get('number')}화 대본 감수 {'통과' if verdict == 'pass' else f'확인 {len(issues)}건'}", out["summary"][:300],
           "info" if verdict == "pass" else "warning")
    return json.dumps(out, ensure_ascii=False)


FOCUS = {
    "video": ("영상감수자", "화면", "얼굴·의상·소품·배경이 바이블·앞뒤 컷과 같은가, 2~3초마다 표정 변화, 손짓·동작의 자연스러움(손가락·관절 왜곡), 움직임·카메라 속도, 깜빡임·AI 티, 화면 글자, 설계(프롬프트)대로인가"),
    "voice": ("영상감수자", "음성", "들린 대사가 대본과 글자 그대로인가(빠진 말·바뀐 말), 화자가 맞는가, 같은 인물 목소리(높이·음색·나이)가 목표 미리 듣기·다른 컷과 같은가, 젊고 나긋한 사람 목소리인가(AI 티·중후함), 문장 끝음이 사람답게 자연스럽게 내려가며 흐려지는가(뚝 끊김·기계적 끝음), 잡음·끊김·배경음악 섞임, 입모양과 대사 타이밍"),
    "emotion": ("감정감수자", "감정", "표정·목소리 크기와 높낮이·동작이 대사의 감정선을 순서대로 따라가는가, 감정 정점에서 표정과 목소리가 함께 가장 큰가, 앞뒤 컷과 감정 온도가 이어지는가, 연기가 과하거나 밋밋하지 않은가"),
}


def review_take_focus(take_id, mode):
    """생성된 영상을 한 가지 관점(영상·음성·감정)으로만 다시 감수한다. 컷 상태는 바꾸지 않고 결과만 남긴다(대표가 보고 '보완 요청')."""
    who, label, what = FOCUS[mode]
    take = rpc("agent_get_take", p_token=TOKEN, p_id=take_id)
    cut = take["cut"]
    ep = cut["episode_id"]
    ctx = rpc("agent_context", p_token=TOKEN, p_episode=ep, p_version=cut.get("script_version_id"))
    model = setting(ctx, "generation", "claude_reviewer", "claude-sonnet-5-5")
    src = os.path.join(HOME, "work", f"{take_id}_{mode}.mp4")
    prev = (take.get("files") or {}).get("preview")
    if prev:
        fetch_to(storage_signed_url("takes", prev, 900), src)
    elif take.get("remote_url"):
        fetch_to(take["remote_url"], src)
    else:
        raise RuntimeError("감수할 영상 파일이 없습니다")
    content = []
    try:
        if mode in ("video", "emotion"):
            progress(f"{cut['code']} {who}가 {label} 감수: 장면을 1초 간격으로 보는 중")
            fdir = os.path.join(HOME, "work", f"ff_{take_id}_{mode}")
            os.makedirs(fdir, exist_ok=True)
            ff("-i", src, "-vf", "fps=1,scale=448:-2", "-frames:v", "16", "-q:v", "4", os.path.join(fdir, "f_%02d.jpg"))
            for i, fp in enumerate(sorted(glob.glob(os.path.join(fdir, "f_*.jpg")))):
                with open(fp, "rb") as f:
                    content += [{"type": "text", "text": f"{i}초"}, {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": base64.b64encode(f.read()).decode()}}]
            shutil.rmtree(fdir, ignore_errors=True)
        if mode in ("voice", "emotion"):
            if not has_audio(src):
                if mode == "voice":
                    raise RuntimeError("이 영상에는 소리가 없습니다(음성 감수 불가)")
            else:
                progress(f"{cut['code']} {who}가 {label} 감수: 소리 받아쓰기·크기·높낮이 분석 중")
                wav = os.path.join(HOME, "work", f"fa_{take_id}_{mode}.wav")
                ff("-i", src, "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", wav)
                heard, words = "", []
                try:
                    heard, words = stt_words(wav, setting(ctx, "generation", "stt_model", "scribe_v1"))
                except Exception as ex:
                    log(f"받아쓰기 실패: {ex}")
                content.append({"type": "text", "text": "[영상 소리 분석]\n들린 대사(받아쓰기): " + (heard or "(실패)") + "\n단어별 시간: " + json.dumps(words[:120], ensure_ascii=False)
                                + "\n1초마다 크기(dBFS)·높낮이(Hz): " + json.dumps(curve_summary(audio_curve(wav)), ensure_ascii=False)
                                + "\n목표 대사 미리 듣기: " + json.dumps([{k: ln.get(k) for k in ("speaker", "text", "direction", "tags", "analysis")} for ln in (cut.get("voice_lines") or [])], ensure_ascii=False)})
                os.remove(wav)
    finally:
        try:
            os.remove(src)
        except OSError:
            pass
    content.append({"type": "text", "text": "[컷 설계]\n" + json.dumps({k: cut.get(k) for k in (
        "code", "seconds", "summary", "dialogue", "emotion", "expression_beats", "camera", "reference_names", "prompt")}, ensure_ascii=False)})
    system = (guide(ctx, who) or f"너는 {who}다.") + f"""

[시리즈 바이블]
{bible_text(ctx)}

[이번 감수: {label}만 본다] {what}
다른 관점은 판단하지 않는다. 0~100점, 문제는 몇 초·무엇이·어떻게 달라야 하는지 감독이 프롬프트에 바로 옮길 수 있게.
<json>{{"score": 0, "verdict": "pass|fix", "summary": "대표용 한두 줄", "issues": [{{"t": "3초", "problem": "", "fix": ""}}], "fix_for_director": "보완 요청에 넣을 한 문단"}}</json>"""
    text, _ = claude(model, system, content, max_tokens=3000, stage="video_review", episode_id=ep, scene_no=cut.get("scene_no"),
                     cut_code=cut.get("code"), note=f"{label} 감수(대표 요청)")
    rv = safe_json(text) or {}
    res = {"verdict": "pass" if rv.get("verdict") == "pass" else "fix", "score": num(rv.get("score")), "summary": str(rv.get("summary") or "")[:300],
           "issues": [f"{i.get('t') or ''} {i.get('problem') or ''}{' → ' + i['fix'] if i.get('fix') else ''}".strip() for i in (rv.get("issues") or []) if isinstance(i, dict)][:8],
           "fix": str(rv.get("fix_for_director") or "")[:600] or None, "take_id": take_id, "at": datetime.now().isoformat(timespec="seconds")}
    rpc("agent_update_cut", p_token=TOKEN, p_id=cut["id"], p={"reviews": {"after_" + mode: res}})
    notify(f"{cut['code']} {label} 감수 {'통과' if res['verdict'] == 'pass' else '확인 필요'}" + (f" ({res['score']}점)" if res["score"] is not None else ""), res["summary"][:300])
    return f"{label} 감수 {res['verdict']} ({res['score']}점)"


@task("cut_review")
def flow_review(t):
    """편집실 흐름 감수: 타임라인에 놓인 컷들을 순서대로 이어 보며 영상감수자(화면 연결)·감정감수자(감정·대사 흐름)가
    대본과 맞춰 보고, 특히 컷과 컷 사이가 어색한 곳을 찾아 '감독에게 보낼 보완 요청'으로 정리한다. 컷은 바꾸지 않는다(대표가 고르고 지시를 덧붙여 보냄)."""
    p = t.get("payload") or {}
    ed = rpc("agent_get_edit", p_token=TOKEN, p_project=p["project_id"]) or {}
    tl = (ed.get("project") or {}).get("timeline") or {}
    clips, total, _ = tl_layout(tl)
    if not clips:
        raise RuntimeError("타임라인에 컷이 없습니다. 먼저 '영상 가져오기'로 컷을 넣어 주세요")
    clips = clips[:60]
    progress(f"흐름 감수 시작: 타임라인 {len(clips)}컷 · {total:.1f}초를 순서대로 봅니다")
    ep0 = (ed.get("episode") or {}).get("id") or t.get("episode_id")
    ctx = rpc("agent_context", p_token=TOKEN, p_episode=ep0)
    model = setting(ctx, "generation", "claude_reviewer", "claude-sonnet-5-5")
    # 화별 확정 대본(씬 본문)
    scripts = {}
    def scene_body(ep, no):
        if ep not in scripts:
            vers = rpc("agent_script_versions", p_token=TOKEN, p_episode=ep) or []
            conf = next((v for v in reversed(vers) if v.get("status") == "confirmed"), None) or (vers[-1] if vers else None)
            scripts[ep] = {n: (h + "\n" + b) for n, h, b in split_scenes((conf or {}).get("content") or "")} if conf else {}
        return (scripts[ep].get(inum(no)) or "")[:2500]
    work = os.path.join(HOME, "work", f"flow_{t['id']}")
    os.makedirs(work, exist_ok=True)
    rows, files = [], {}
    try:
        for i, c in enumerate(clips):
            progress(f"① 준비 {i + 1}/{len(clips)}: {((ed.get('takes') or {}).get(c.get('take_id')) or {}).get('code') or '컷'} 영상 받아 장면 4장(시작·0.6초·가운데·끝)·소리 크기 뽑는 중")
            take = rpc("agent_get_take", p_token=TOKEN, p_id=c["take_id"]) or {}
            cut = take.get("cut") or {}
            src = files.get(c["take_id"])
            if not src:
                src = os.path.join(work, f"{len(files)}.mp4")
                prev = (take.get("files") or {}).get("preview")
                try:
                    if prev:
                        fetch_to(storage_signed_url("takes", prev, 900), src)
                    elif take.get("remote_url"):
                        fetch_to(take["remote_url"], src)
                    else:
                        src = None
                except Exception as ex:
                    log(f"흐름 감수: 영상 받기 실패 {cut.get('code')}: {ex}")
                    src = None
                files[c["take_id"]] = src
            a, b = float(c["in"]), float(c["out"])
            row = {"i": i, "clip": c["id"], "cut_id": cut.get("id"), "code": cut.get("code") or "", "episode_id": cut.get("episode_id"),
                   "timeline": f"{c['start']:.1f}~{c['start'] + c['dur']:.1f}초", "used": f"원본 {a:.1f}~{b:.1f}초", "gap_before": c.get("gap") or 0,
                   "summary": cut.get("summary"), "dialogue": cut.get("dialogue"), "emotion": cut.get("emotion"), "camera": cut.get("camera"),
                   "prompt": cut.get("prompt"), "staging": cut.get("staging"), "scene_no": cut.get("scene_no"), "frames": []}
            if src:
                for tag, at in (("시작", a + 0.05), ("0.6초", min(b - 0.1, a + 0.6)), ("가운데", (a + b) / 2), ("끝", max(a, b - 0.12))):
                    fp = os.path.join(work, f"f{i}_{len(row['frames'])}.jpg")
                    try:
                        ff("-ss", f"{at:.2f}", "-i", src, "-frames:v", "1", "-vf", "scale=384:-2", "-q:v", "5", fp)
                        row["frames"].append((tag, fp))
                    except Exception:
                        pass
                if has_audio(src):
                    wav = os.path.join(work, f"a{i}.wav")
                    try:
                        ff("-ss", f"{a:.2f}", "-t", f"{b - a:.2f}", "-i", src, "-vn", "-ac", "1", "-ar", "8000", wav)
                        cv = audio_curve(wav, 0.1)
                        loud = [x for x in cv if x["db"] > -42]
                        row["sound"] = {"첫소리까지초": round(loud[0]["t"], 1) if loud else None,
                                        "끝소리뒤_조용한초": round(cv[-1]["t"] - loud[-1]["t"], 1) if loud and cv else None,
                                        "시작0.3초_dB": round(sum(x["db"] for x in cv[:3]) / max(1, len(cv[:3])), 1) if cv else None,
                                        "끝0.3초_dB": round(sum(x["db"] for x in cv[-3:]) / max(1, len(cv[-3:])), 1) if cv else None}
                    except Exception as ex:
                        log(f"흐름 감수: 소리 분석 실패 {cut.get('code')}: {ex}")
                else:
                    row["sound"] = {"소리": "없음"}
            snd = row.get("sound") or {}
            progress(f"① 준비 {i + 1}/{len(clips)}: {row['code']} 끝 — 장면 {len(row['frames'])}장"
                     + (f", 첫소리 {snd.get('첫소리까지초')}초·끝 정적 {snd.get('끝소리뒤_조용한초')}초" if snd.get("첫소리까지초") is not None else (", 소리 없음" if snd.get("소리") else ""))
                     + ("" if src else " (영상 파일 없음 — 대본만으로 봄)"))
            rows.append(row)
        # 씬별 대본
        scene_txt = {}
        for r in rows:
            k = (r["episode_id"], r["scene_no"])
            if k not in scene_txt and r["episode_id"]:
                scene_txt[k] = scene_body(r["episode_id"], r["scene_no"])
        progress(f"② 대본: 확정본에서 씬 {len(scene_txt)}개 불러옴(" + ", ".join(f"S#{k[1]}" for k in list(scene_txt)[:12]) + ")"
                 + ("" if all(scene_txt.values()) else " — 확정본에 없는 씬이 있어 그 부분은 컷 설계로만 봄"))
        system = (guide(ctx, "영상감수자") or "너는 영상감수자다.") + "\n\n" + (guide(ctx, "감정감수자") or "너는 감정감수자다.") + f"""

[시리즈 바이블]
{bible_text(ctx, 40)}

[이번 일: 편집실 흐름 감수 — 영상감수자와 감정감수자가 함께]
타임라인에 놓인 컷을 순서대로 이어 본다. 컷 하나하나의 완성도보다 '이어 볼 때 자연스러운가'를 본다. 특히 컷과 컷 사이.
- 영상감수자(화면·구도): 앞 컷 '끝' 장면과 다음 컷 '시작' 장면의 인물 위치·시선·자세·의상·빛·배경이 이어지는가,
  구도가 정리돼 있는가 — 샷 크기(풀·미디엄·바스트·클로즈업)가 이야기에 맞게 바뀌는가(같은 크기 반복·이유 없는 급변),
  카메라 높이·각도, 인물 배치(화면 왼쪽/오른쪽, 머리 위 여백, 잘린 곳), 180도 규칙(두 인물의 좌우가 컷마다 뒤바뀌지 않는가),
  시선 방향이 상대와 맞는가, 같은 장소의 공간 배치(문·창·소품 위치)가 컷마다 같은가,
  컷 시작이 굳어 있거나(시작과 0.6초가 거의 같음) 끝에서 동작이 멈추는가,
  몸이 망가졌는가(손·팔·손가락 개수가 이상함, 손이 겹치거나 녹아 붙음, 사람이 늘어남, 얼굴 일그러짐) — 보이면 꼭 remake와 원인(프롬프트의 HANDS·FRAME·ANATOMY 부족 등)을 적는다.
- 부드러운 연결(대표 기준 1순위): 이어 볼 때 이질감이 없는가. 씬 경계와 매치컷을 따로 본다 — 앞 클립 '끝'과 다음 클립 '시작'의 시선·고개 방향,
  화면 위치·크기, 빛 방향이 튀는가(매치컷인데 방향이 반대, 넓은 화면 연달아, 이유 없는 큰 크기·각도 점프). 튀면 type "연결"로 적는다.
- 감정감수자: 대본 씬과 비교해 감정이 앞 컷에서 다음 컷으로 자연스럽게 이어지는가(갑자기 다른 감정에서 시작 등),
  대사 순서·누락이 대본과 맞는가, 대사 사이 쉼(첫소리까지초·끝소리뒤_조용한초)이 너무 길거나 짧아 리듬이 깨지는가, 컷 경계에서 소리 크기가 튀는가.
- 편집으로 고칠 수 있는 것(앞뒤 몇 초 잘라내기, 정적 줄이기)은 edit_fix에 적고 remake=false.
  다시 만들어야 하는 것만 remake=true와 fix_for_director(감독이 프롬프트에 바로 옮길 수 있게, 앞뒤 컷과 어떻게 이어져야 하는지 구체적으로).
  다시 만들 컷은 prompt_rewrite에 그 컷의 프롬프트를 처음부터 다시 쓴다(지금 프롬프트와 같은 형식·언어, 대사는 그대로,
  구도·샷 크기·인물 배치·시선·앞 컷에서 이어지는 시작 자세를 분명히).
- 대사는 바꾸라고 하지 않는다. 문제 없는 곳은 적지 않는다. 다시 만들 컷은 꼭 필요한 것만.
- 상호 피드백: 같은 문제가 다음 화에서 처음부터 안 생기게, 원인이 있는 사람에게 교훈(lessons)을 남긴다.
  감독(컷 설계·구도·카메라·컷 나누는 자리), 작가실(씬 구성·감정선·지문), 대본감수자(대본↔컷 대조에서 놓친 것),
  코디네이터(바이블 묘사·장소 공간 배치·의상 등 고정 요소의 프롬프트). rule은 그 사람이 다음에 그대로 따를 한 문장. 3개 이하.
<json>{{"summary": "대표용 두세 줄: 전체 흐름이 어색한 가장 큰 이유",
 "issues": [{{"where": "S01 C02 → S01 C03 (경계) 또는 S01 C02", "cut": "다시 만들거나 고칠 컷 code(E01-S01-C03 형식)", "who": "영상감수자|감정감수자",
   "type": "연결|굳은 시작|끝 멈춤|감정 튐|대본 불일치|리듬|소리", "problem": "무엇이 어떻게 어색한지", "edit_fix": "편집으로 고칠 방법(없으면 빈칸)",
   "remake": true, "fix_for_director": "감독에게 보낼 보완 요청 한 문단", "prompt_rewrite": "다시 쓴 프롬프트(remake일 때만)"}}],
 "lessons": [{{"fingerprint": "짧은-영문-열쇠", "targets": ["감독|작가실|대본감수자|코디네이터"], "category": "camera|continuity|expression|emotion_tone|dialogue|motion|location|prompt|other",
   "problem": "무엇이 반복해서 어색했나", "rule": "다음부터 이렇게", "severity": "보통|치명"}}]}}</json>"""
        issues, summaries, lessons = [], [], []
        step = 14
        for s0 in range(0, len(rows), step - 1):
            part = rows[s0:s0 + step]
            if s0 and len(part) < 2:
                break
            content = []
            for r in part:
                content.append({"type": "text", "text": "[컷] " + json.dumps({k: r.get(k) for k in ("code", "timeline", "used", "gap_before", "summary", "dialogue", "emotion", "camera", "staging", "sound", "prompt")}, ensure_ascii=False)})
                for tag, fp in r["frames"]:
                    with open(fp, "rb") as f:
                        content += [{"type": "text", "text": f"{r['code']} {tag}"}, {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": base64.b64encode(f.read()).decode()}}]
            keys = []
            for r in part:
                k = (r["episode_id"], r["scene_no"])
                if k not in keys:
                    keys.append(k)
            content.append({"type": "text", "text": "[대본(확정본) — 이 컷들이 속한 씬]\n" + "\n\n".join(scene_txt.get(k) or "" for k in keys)[:12000]})
            progress(f"③ 감수 {s0 + 1}~{s0 + len(part)}컷: 영상감수자(구도·연결)·감정감수자(감정·대사·리듬)가 "
                     f"{part[0]['code']} ~ {part[-1]['code']}를 대본 씬과 맞춰 보는 중 (장면 {sum(len(r['frames']) for r in part)}장)")
            text, _ = claude(model, system, content, max_tokens=5000, stage="video_review", episode_id=ep0, note="편집실 흐름 감수")
            r = safe_json(text) or {}
            if r.get("summary"):
                summaries.append(r["summary"])
            got = [x for x in (r.get("issues") or []) if isinstance(x, dict)]
            issues += got
            lessons += [x for x in (r.get("lessons") or []) if isinstance(x, dict) and x.get("rule")]
            vw = sum(1 for x in got if "영상" in str(x.get("who"))); em = len(got) - vw
            progress(f"③ 감수 {s0 + 1}~{s0 + len(part)}컷 끝: 확인 {len(got)}건(영상감수자 {vw} · 감정감수자 {em}), 다시 만들 컷 "
                     f"{len({x.get('cut') for x in got if x.get('remake')})}개" + (" — " + "; ".join(f"{x.get('where') or x.get('cut')}: {x.get('problem')}" for x in got[:4])[:250] if got else ""))
    finally:
        shutil.rmtree(work, ignore_errors=True)
    by_code = {r["code"]: r for r in rows if r["code"]}
    out_issues, seen = [], set()
    for x in issues[:60]:
        code = (x.get("cut") or "").strip()
        r = by_code.get(code) or next((v for k, v in by_code.items() if code and (k.endswith(code) or code.replace(" ", "-") in k)), None)
        key = (code, x.get("problem"))
        if key in seen:
            continue
        seen.add(key)
        out_issues.append({**{k: x.get(k) for k in ("where", "who", "type", "problem", "edit_fix", "fix_for_director", "prompt_rewrite")},
                           "cut": r["code"] if r else code, "cut_id": r["cut_id"] if r else None, "episode_id": r["episode_id"] if r else None,
                           "scene_no": r["scene_no"] if r else None, "clip": r["clip"] if r else None, "remake": bool(x.get("remake")) and bool(r)})
    remake = len({i["cut_id"] for i in out_issues if i["remake"]})
    # 상호 피드백: 원인이 있는 사람(감독·작가실·대본감수자·코디네이터)에게 교훈으로 남긴다(같은 문제가 두 번 나오거나 대표가 켜면 다음 제작부터 적용)
    sid = ((ctx.get("series") or {}).get("id")) or (ed.get("episode") or {}).get("series_id")
    out_lessons, seenf = [], set()
    roles = ("감독", "작가실", "대본감수자", "코디네이터")
    for l in lessons[:12]:
        fp = re.sub(r"[^a-z0-9-]", "", str(l.get("fingerprint") or "").lower())[:60] or ("flow-" + hashlib.md5(l["rule"].encode()).hexdigest()[:8])
        if fp in seenf:
            continue
        seenf.add(fp)
        tg = [x for x in (l.get("targets") or []) if x in roles] or ["감독"]
        row = {"fingerprint": "flow:" + fp, "targets": tg, "category": l.get("category") or "other", "problem": l.get("problem") or "",
               "rule": l["rule"], "severity": l.get("severity") or "보통"}
        try:
            got = rpc("agent_add_lesson", p_token=TOKEN, p_lesson={**row, "series_id": sid, "sources": ["영상감수자", "감정감수자"],
                                                                  "cut_refs": sorted({i["cut"] for i in out_issues if i.get("cut")})[:20]}) or {}
            row.update({"id": got.get("id"), "status": got.get("status"), "hit_count": got.get("hit_count")})
        except Exception as ex:
            log(f"흐름 감수 교훈 기록 실패: {ex}")
        out_lessons.append(row)
        progress(f"④ 피드백 → {'·'.join(tg)}: {row['rule'][:120]} ({'지금부터 적용' if row.get('status') == 'active' else '후보 — 한 번 더 나오거나 대표가 켜면 적용'})")
    out = {"summary": " ".join(summaries)[:900] or ("이어 보기에 큰 문제 없음" if not out_issues else ""), "issues": out_issues,
           "lessons": out_lessons, "clips": len(rows), "remake_cuts": remake, "project_id": p["project_id"], "at": datetime.now().isoformat(timespec="seconds")}
    for i in out_issues:   # 다시 만들 컷은 대표 승인 요청으로(홈·제작·편집·지시 탭 + 알림). 승인 전에는 만들지 않는다
        if i.get("remake") and i.get("cut_id"):
            request_remake(i.get("episode_id") or ep0, {"id": i["cut_id"], "code": i.get("cut"), "scene_no": i.get("scene_no")}, "편집실 흐름 감수",
                           f"{i.get('where') or i.get('cut')}: {i.get('problem') or ''}", i.get("fix_for_director") or i.get("problem"),
                           kind="continuity" if i.get("type") in ("연결", "굳은 시작", "끝 멈춤") else "flow")
    progress(f"⑤ 정리 끝: 확인 {len(out_issues)}건 · 다시 만들 컷 {remake}개 · 피드백 {len(out_lessons)}건 — 편집 탭에서 고르고 지시를 덧붙여 보내 주세요")
    notify(f"편집실 흐름 감수: 확인 {len(out_issues)}건 · 다시 만들 컷 {remake}개", out["summary"][:300], "info" if not out_issues else "warning")
    return json.dumps(out, ensure_ascii=False)


def t_cut_review(t):
    """작가실이 가져온 컷 설계를 제작 전에 감수: mode emotion(감정감수자: 대사·소리·감정선) | video(영상감수자: 화면·동작·일관성).
    고칠 수 있는 것은 감수자가 프롬프트를 직접 고치고(대표 승인 없이 설계 단계만), 결과를 컷마다 남긴다."""
    ep = t["episode_id"]
    p = t.get("payload") or {}
    if p.get("mode") == "script":
        return script_review(t)
    if p.get("mode") == "flow":
        return flow_review(t)
    mode = p.get("mode") if p.get("mode") in ("emotion", "video") else "emotion"
    who = "감정감수자" if mode == "emotion" else "영상감수자"
    ctx = rpc("agent_context", p_token=TOKEN, p_episode=ep)
    cuts = [c for c in (rpc("agent_list_cuts", p_token=TOKEN, p_episode=ep) or []) if c.get("status") in ("designed", "hold", "failed")]
    if not cuts:
        return "감수할 컷이 없습니다(설계 전이거나 모두 생성됨)"
    rmodel = setting(ctx, "generation", "claude_reviewer", "claude-sonnet-5-5")
    rules = VIDEO_REVIEW_RULES if mode == "video" else ""
    def slim(c):
        return {k: c.get(k) for k in ("scene_no", "cut_no", "code", "seconds", "summary", "dialogue", "emotion", "expression_beats", "camera",
                                      "reference_names", "prompt", "voice_lines", "continue_prev")}
    def review_chunk(chunk):
        if mode == "emotion":
            r = review_cuts(ctx, ep, [slim(c) for c in chunk], rmodel)
            return {(int(x.get("scene_no") or 0), int(x.get("cut_no") or 0)): x for x in (r.get("cuts") or []) if isinstance(x, dict)}
        system = (guide(ctx, "영상감수자") or "너는 영상감수자다.") + f"""

[시리즈 바이블]
{bible_text(ctx)}

{rules}

[답 형식] 고칠 컷만 fixed_prompt(고친 영어 프롬프트 전체)를 준다. 대사는 바꾸지 않는다.
<json>{{"cuts": [{{"scene_no": 1, "cut_no": 1, "verdict": "pass|fix", "issues": ["…"], "fixed_prompt": ""}}]}}</json>"""
        text, _ = claude(rmodel, system, "[컷 설계]\n" + json.dumps([slim(c) for c in chunk], ensure_ascii=False), max_tokens=12000,
                         stage="prompt_review", episode_id=ep, note=f"영상감수자 컷 감수({len(chunk)}컷)")
        return {(int(x.get("scene_no") or 0), int(x.get("cut_no") or 0)): x for x in (safe_json(text).get("cuts") or []) if isinstance(x, dict)}
    chunks = [cuts[i:i + 8] for i in range(0, len(cuts), 8)]
    progress(f"{who}가 컷 {len(cuts)}개를 {len(chunks)}묶음으로 동시에 감수하는 중")
    res = parallel([(lambda ch=ch: review_chunk(ch)) for ch in chunks], workers=4)
    verdicts = {}
    for r in res:
        if isinstance(r, dict):
            verdicts.update(r)
    n_pass = n_fix = n_err = 0
    for c in cuts:
        v = verdicts.get((int(c["scene_no"]), int(c["cut_no"])))
        if not v:
            n_err += 1
            continue
        upd = {}
        fixed = False
        if v.get("verdict") == "fix":
            newp = (v.get("fixed_prompt") or "").strip()
            if mode == "emotion" and not newp and v.get("fix"):   # 감정감수자는 고칠 점만 주면 → 프롬프트에 반영해 다시 쓰게
                txt, _ = claude(rmodel, "너는 감정감수자다. 아래 지적을 반영해 이 컷의 영어 영상 프롬프트를 고쳐 쓴다. 대사는 한국어 원문 그대로. 답은 <json>{\"prompt\": \"\"}</json>",
                                json.dumps({"cut": slim(c), "fix": v.get("fix"), "issues": v.get("issues")}, ensure_ascii=False),
                                max_tokens=3000, stage="prompt_review", episode_id=ep, note="감정감수자 프롬프트 반영")
                newp = (safe_json(txt).get("prompt") or "").strip()
            if len(newp) > 40:
                upd["prompt"] = newp
                fixed = True
        upd["reviews"] = {mode: {"verdict": "pass" if v.get("verdict") != "fix" else ("fixed" if fixed else "fix"),
                                 "issues": [str(x)[:200] for x in (v.get("issues") or [])][:6], "fix": str(v.get("fix") or "")[:300] or None,
                                 "at": datetime.now().isoformat(timespec="seconds")}}
        rpc("agent_update_cut", p_token=TOKEN, p_id=c["id"], p=upd)
        if v.get("verdict") == "fix":
            n_fix += 1
        else:
            n_pass += 1
    msg = f"{who} 감수: {len(cuts)}컷 중 통과 {n_pass} · 고침 {n_fix}" + (f" · 답 없음 {n_err}" if n_err else "")
    notify(f"{(ctx.get('episode') or {}).get('number')}화 {who} 감수 완료", msg + "\n제작 탭에서 확인하고 생성 승인을 눌러 주세요")
    if n_err and not (n_pass + n_fix):
        raise RuntimeError(f"{who}가 컷을 감수하지 못했습니다(답 형식 오류). 다시 시도하면 대부분 해결됩니다")
    return msg


@task("coord_review")
def t_coord_review(t):
    """코디네이터: 적용된 바이블 항목을 감수한다 — 대표 요청 반영, 묘사↔영어 프롬프트 일치, 대본과 어긋남.
    영어 프롬프트만 틀렸으면 직접 보정하고, 묘사 자체를 바꿔야 하면 대표 확인 필요로 넘긴다. 결과는 바이블 카드에 기록."""
    p = t.get("payload") or {}
    if p.get("design_id"):
        return design_check(p["design_id"])
    info = rpc("agent_coord_info", p_token=TOKEN, p_version=p.get("version_id")) or {}
    if not info:
        return "대상 버전이 없습니다(삭제됨)"
    if info.get("status") != "active":
        return "이미 다른 버전으로 바뀌어 감수하지 않음"
    name, cat = info.get("name"), info.get("category")
    hangul = re.search(r"[가-힣]", (info.get("description") or "") + (info.get("details") or ""))
    if (info.get("prompt_pending") or (hangul and not info.get("prompt_en"))) and waited(t) < 300:
        raise Retry(15, f"{name}: 영어 프롬프트 반영이 끝난 뒤 바로 감수합니다")
    if (info.get("description") or "").startswith("(작가실이 사진을 보고 쓰는 중)") and waited(t) < 300:
        raise Retry(15, f"{name}: 코디네이터가 사진을 보고 묘사를 쓰는 중이라 끝난 뒤 감수합니다")
    prev = info.get("prev") or {}
    reason = (info.get("change_reason") or "").strip()
    owner_req = reason if info.get("proposed_by") == "대표" and not re.search(r"(사진을 보고|가져옴|얼굴 고정|Soul)", reason) else ""
    owner_req = re.sub(r"\s*→ (작가실이|코디네이터가) 묘사·프롬프트에 반영:.*$", "", owner_req)
    prompt = (info.get("prompt_en") or "").strip()
    found = script_mentions(info.get("series_id"), name, info.get("summary"), limit=6000) if cat not in ("style", "music") else ""
    system = role_lessons_block(series_lessons(info.get("series_id")), "코디네이터").lstrip() + f"""너는 드라마 제작팀의 코디네이터다. 시리즈 바이블 항목의 묘사·영어 프롬프트를 감수한다.
확인할 것:
1) 대표 요청(있으면)이 한글 묘사와 영어 프롬프트에 정확히 들어갔는가 — 요청을 항목별로 쪼개 하나씩.
2) 영어 프롬프트가 한글 묘사·세부 사항의 눈에 보이는 고정 특징({PROMPT_NEEDS.get(cat, '눈에 보이는 특징')})을 빠짐없이, 어긋나지 않게 담았는가. 한글·이름·브랜드가 섞이지 않았는가.
   생성 서비스 안전 규정에 걸릴 표현이 없는가: 실존 인물(배우·가수 등)을 닮았다는 표현은 이름을 빼고 그 인상을 이목구비 특징으로 바꿔 쓴다. 신체 부위를 성적으로 강조하는 표현(가슴골·노출 등)은 생성 서비스가 거절하므로 '균형 잡힌 글래머러스한 체형'처럼 전체 체형 인상으로 완곡하게 쓴다. 걸릴 표현이 있으면 verdict "fix"로 영어 프롬프트를 완곡하게 고친다(한글 묘사는 그대로 두고 summary에 무엇을 바꿨는지 적는다).
3) 대본 발췌(있으면)와 어긋나는 것(나이·성별·머리·옷·장소 구조 등)이 없는가.
처리:
- 영어 프롬프트만 틀리거나 빠졌으면 verdict "fix"와 fixed_prompt_en(고친 영어 프롬프트 전체, 4~8문장)을 준다. 묘사는 고치지 않는다.
- 대표 요청이 한글 묘사에 빠졌거나 다르게 들어갔으면 verdict "apply"와 fixed_description(요청을 반영해 고친 한국어 묘사 전체), fixed_prompt_en(그에 맞춘 영어 프롬프트 전체)을 준다. 대표 요청은 대표가 직접 시킨 일이므로 그대로 반영한다.
- 요청과 관계없이 묘사가 대본과 부딪히면 고치지 않고 verdict "owner", owner_note에 무엇을 어떻게 고치면 되는지 한국어 한 줄.
- 모두 맞으면 verdict "pass".
checks는 항목마다: item(무엇을 봤는지, 한국어 짧게), status(ok|missing|conflict), where(request|description|prompt|script), note(근거 문구, 짧게).
답 형식: <json>{{"verdict": "pass|fix|apply|owner", "checks": [{{"item": "", "status": "ok", "where": "prompt", "note": ""}}], "fixed_description": "", "fixed_prompt_en": "", "owner_note": "", "summary": "한국어 한 줄"}}</json>"""
    user = (f"항목: {name} ({cat})\n대본 속 역할: {info.get('summary') or '-'}\n"
            f"[대표 요청(고쳐쓰기 '바꾸는 이유·바꿀 내용')]\n{owner_req or '(없음)'}\n\n"
            f"[바로 앞 버전 v{prev.get('version_no', '-')} 묘사]\n{prev.get('description') or '-'}\n[바로 앞 버전 영어 프롬프트]\n{prev.get('prompt_en') or '-'}\n\n"
            f"[지금 v{info.get('version_no')} 묘사]\n{info.get('description') or '-'}\n[지금 세부 사항]\n{info.get('details') or '-'}\n"
            f"[지금 영어 프롬프트]\n{prompt or '(없음 — 묘사를 그대로 씀)'}\n\n[대본에서 이 항목이 나오는 부분]\n{found or '(없음)'}")
    # 기준 사진도 본다: 묘사와 맞는지, 글자·이름표·자막이 찍혀 있지 않은지, (인물) 같은 사람인지
    blocks = []
    for i, path in enumerate((info.get("image_paths") or [])[:4], 1):
        tmp = os.path.join(HOME, "work", f"cv_{uuid.uuid4().hex[:6]}.img")
        try:
            fetch_to(storage_signed_url("bible", path, 3600), tmp)
            blocks += photo_block_large(tmp, f"[기준 사진 {i}]")
        except Exception as ex:
            log(f"감수용 사진 받기 실패: {ex}")
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
    if blocks:
        system += f"""
4) 기준 사진({len(blocks) // 2}장)도 본다: {'인물은 얼굴(나이 인상·성별·이목구비)과 몸(체형·비율·몸매)만 묘사와 맞는지(의상·액세서리·헤어스타일·배경은 장면마다 바뀌니 보지 않음)' if cat == 'character' else '묘사·영어 프롬프트와 맞는가(구조·재질·색)'},
   사진 안에 글자·이름표·자막·워터마크·로고가 찍혀 있지 않은가(예: 다른 사람 이름 같은 한글·영문 글자), {'모든 사진이 같은 사람인가, ' if cat == 'character' else ''}실사인가.
   문제가 있으면 photo_verdict "redo"와 photo_issues(한국어, 사진 번호와 무엇이 문제인지)를 준다. 문제없으면 photo_verdict "ok".
답 형식에 "photo_verdict": "ok|redo", "photo_issues": ["…"]를 함께 넣는다."""
    progress(f"코디네이터가 {name} v{info.get('version_no')}을(를) 감수하는 중" + (f"(기준 사진 {len(blocks) // 2}장 포함)" if blocks else ""))
    text, _ = claude("claude-sonnet-5-5", system, ([{"type": "text", "text": user}] + blocks) if blocks else user,
                     max_tokens=4000, stage="other", note=f"코디네이터 감수: {name}")
    d = safe_json(text)
    verdict = d.get("verdict") if d.get("verdict") in ("pass", "fix", "apply", "owner") else None
    if not verdict:
        raise RuntimeError(f"코디네이터 답이 형식에 맞지 않았습니다(감수 기록 없음). 다시 시도하면 대부분 해결됩니다. 답 앞부분: {text.strip()[:120]!r}")
    checks = [c for c in (d.get("checks") or []) if isinstance(c, dict)][:20]
    after = None
    applied_desc = False
    if verdict == "apply":   # 대표 요청이 묘사에 빠짐 → 코디네이터가 요청대로 묘사·프롬프트를 고친다
        nd = (d.get("fixed_description") or "").strip()
        if len(nd) >= 10 and owner_req:
            rpc("agent_bible_set_description", p_token=TOKEN, p_version=info["version_id"], p_description=nd, p_details=info.get("details") or "",
                p_reason=f"{owner_req} → 코디네이터가 묘사·프롬프트에 반영: 감수에서 빠진 요청을 넣음")
            for c in checks:
                if c.get("status") in ("missing", "conflict") and c.get("where") in ("request", "description"):
                    c["status"] = "fixed"
            verdict, applied_desc = "fix", True
        else:
            verdict = "owner"
            d["owner_note"] = d.get("owner_note") or "대표 요청이 묘사에 빠졌는데 고친 묘사가 비었습니다. 고쳐쓰기에서 묘사 칸에 직접 적어 주세요"
    if verdict == "fix":
        after = clean_en(json.dumps({"prompt_en": d.get("fixed_prompt_en") or ""}))
        if after:
            rpc("agent_bible_set_prompt", p_token=TOKEN, p_version=info["version_id"], p_prompt=after)
            for c in checks:
                if c.get("status") in ("missing", "conflict") and c.get("where") == "prompt":
                    c["status"] = "fixed"
        elif applied_desc:   # 묘사는 고쳤고 영어 프롬프트는 곧 새로 씀(묘사가 바뀌면 자동으로 다시 돎)
            d["summary"] = (d.get("summary") or "") + " · 영어 프롬프트는 고친 묘사로 곧 새로 씁니다"
        else:
            verdict = "owner"
            d["owner_note"] = d.get("owner_note") or "영어 프롬프트를 고쳐야 하는데 보정안이 비었습니다. 다시 감수를 누르거나 묘사를 더 자세히 적어 주세요"
    final = {"pass": "pass", "fix": "fixed", "owner": "owner"}[verdict]
    photo_redo = bool(blocks) and d.get("photo_verdict") == "redo"
    rpc("agent_bible_review_save", p_token=TOKEN, p={
        "series_id": info.get("series_id"), "entry_id": info["entry_id"], "version_id": info["version_id"], "version_no": info.get("version_no"),
        "verdict": final, "request": owner_req or None, "checks": checks, "prompt_before": prompt or None, "prompt_after": after,
        "owner_note": (d.get("owner_note") or "")[:500] or None, "summary": (d.get("summary") or "")[:300],
        "photo_redo": photo_redo, "photo_issues": [str(x)[:200] for x in (d.get("photo_issues") or [])][:8] if photo_redo else []})
    if photo_redo:
        notify(f"코디네이터: {name} 사진 다시 만들기 추천", "; ".join(map(str, (d.get("photo_issues") or [])[:3]))[:300]
               + "\n바이블 카드의 '감수·반영 기록'에서 [다시 적용해서 사진 만들기]를 누르세요", "warning")
    elif final == "owner":
        notify(f"코디네이터: {name} 확인이 필요합니다", (d.get("owner_note") or d.get("summary") or "")[:300] + "\n바이블 카드의 '감수·반영 기록'에서 볼 수 있습니다", "warning")
    return f"{name} v{info.get('version_no')} 감수: " + {"pass": "반영 확인", "fixed": "영어 프롬프트 보정", "owner": "대표 확인 필요"}[final] + (" · 사진 다시 만들기 추천" if photo_redo else "")



@task("bible_place")
def t_bible_place(t):
    """대표가 추가한 소품(등)을 대본 어느 화·씬에 넣으면 좋을지 제작자가 판단해 추천한다. 필요하면 영어 고정 묘사도 쓴다."""
    p = t.get("payload") or {}
    info = rpc("agent_bible_place_info", p_token=TOKEN, p_entry=p.get("entry_id")) or {}
    e = info.get("entry") or {}
    if not e:
        return "항목이 없습니다(삭제됨)"
    eps = [x for x in info.get("episodes") or [] if (x.get("text") or "").strip()]
    if not eps and p.get("place") is not False:
        raise RuntimeError("대본이 들어간 화가 없어 추천할 수 없습니다. 대본 탭에서 대본을 먼저 넣어 주세요")
    want_desc = bool(p.get("write_description"))
    progress(f"작가실이 대본 {len(eps)}개 화를 읽고 '{e.get('name')}'이(가) 잘 보일 화·씬을 고르는 중")
    budget = max(8000, 240000 // max(1, len(eps)))
    scripts = "\n\n".join(f"[{x['number']}화 {x.get('title') or ''}]\n{(x.get('text') or '')[:budget]}" for x in eps)
    system = """너는 드라마 작가실이다. 대표가 바이블에 직접 넣은 장소·배경·소품은 광고(PPL·협찬)일 가능성이 높다.
대본의 어느 화·씬에 넣으면 시청자에게 가장 '세게' 보일지 판단해 추천하고, 그 씬에서 어떻게 강하게 보여 줄지 조정안을 낸다.
- 노출이 강한 곳을 우선: 인물이 직접 쓰거나 만지는 순간, 감정이 터지는 장면, 화의 첫 장면·마지막 장면, 반복 등장으로 기억에 남는 곳.
- 화면에서 크게·오래: 클로즈업이나 화면 중앙, 3초 이상, 조명이 닿게. 장소·배경은 인물이 들어서는 와이드 숏으로 공간이 한눈에 보이게.
- 그래도 이야기 흐름은 해치지 않는다: 대사를 새로 쓰거나 줄거리를 바꾸지 않고, 화면 안 배치·행동·카메라로 강조한다.
- 씬 번호는 그 화 대본의 씬 순서(1부터). 대본에 실제로 있는 씬만 고른다.
- 추천은 2~5곳, 좋은 순서대로. 각 추천: reason(왜 여기인지, 한국어 1~2문장), how(화면에서 어떻게 세게 보이게 할지: 누가 들고/어디 놓이고/카메라가 얼마나 크게·몇 초 잡는지, 한국어 1~2문장).
- description: 요청이 있을 때만. 영상·사진 모델에 그대로 넣을 영어 고정 묘사 3~6문장(모양·비율·크기·재질·질감·색·무늬·낡은 정도). 실존 브랜드 이름 금지. 요청이 없으면 빈 문자열.
답 형식: <json>{"placements": [{"ep": 1, "scene": 1, "reason": "", "how": ""}], "description": ""}</json>"""
    user = (f"시리즈: {(info.get('series') or {}).get('title', '')}\n"
            f"새 항목: {e.get('name')} ({e.get('category')})\n대표 설명: {e.get('summary') or '-'}\n"
            f"지금 묘사: {e.get('description') or '-'}\n세부 사항·대표 희망: {e.get('details') or '-'}\n"
            f"대표가 원하는 쓰임(있으면 우선 반영): {p.get('hint') or '-'}\n"
            f"영어 고정 묘사 필요: {'예' if want_desc else '아니오'}\n\n"
            f"[바이블의 다른 항목]\n{json.dumps(info.get('others') or [], ensure_ascii=False)[:6000]}\n\n[대본]\n{scripts}")
    text, _ = claude("claude-opus-5-5", system, user, max_tokens=4000, stage="other", note=f"바이블 항목 배치 추천: {e.get('name')}")
    d = pick_json(text)
    desc = (d.get("description") or "").strip()
    if want_desc and desc and e.get("version_id"):
        rpc("agent_bible_set_description", p_token=TOKEN, p_version=e["version_id"], p_description=desc, p_details=e.get("details") or "",
            p_reason="대표가 소품 추가 · 설명을 보고 묘사 자동 작성")
    if p.get("place") is False:  # 대표가 추천을 원하지 않음: 묘사만
        return f"{e.get('name')} 묘사 {len(desc)}자"
    nums = {int(x["number"]) for x in eps}
    items = []
    for x in d.get("placements") or []:
        try:
            ep, sc = inum(x.get("ep")), inum(x.get("scene"))
        except (TypeError, ValueError):
            continue
        if ep in nums and sc > 0:
            items.append({"ep": ep, "scene": sc, "reason": str(x.get("reason") or "")[:400], "how": str(x.get("how") or "")[:400],
                          "accepted": False, "note_id": None})
    if not items:
        raise RuntimeError("추천할 화·씬을 찾지 못했습니다")
    rpc("agent_bible_save_placement", p_token=TOKEN, p_entry=e["id"], p_items=items[:5])
    notify(f"{e.get('name')} 넣을 곳 추천 {len(items[:5])}곳", "바이블 탭 카드에서 '넣기'를 누르면 그 씬 감독 메모로 들어갑니다")
    return f"{e.get('name')} 추천 {len(items[:5])}곳"


@task("voice_cast")
def t_voice_cast(t):
    """시리즈 인물 전체의 목소리 설명·시험 대사를 Claude가 쓰고, 인물마다 후보 3개를 만들도록 이어서 맡긴다."""
    p = t.get("payload") or {}
    sid = t.get("series_id") or p.get("series_id")
    cast = rpc("agent_series_cast", p_token=TOKEN, p_series=sid) or {}
    chars = [c for c in cast.get("characters") or [] if (p.get("redo") or not c.get("voice_id")) and not c.get("open_design")]
    if p.get("entry_ids"):
        chars = [c for c in chars if c["entry_id"] in p["entry_ids"]]
    else:   # 자동 추천은 원래 인물만(동일인의 다른 모습은 그 목소리를 같이 씀)
        chars = [c for c in chars if not c.get("same_as")]
    if not chars:
        return "목소리를 새로 만들 인물이 없습니다(이미 정했거나 후보가 기다리는 중)"
    title = (cast.get("series") or {}).get("title", "")
    progress(f"작가실이 「{title}」 인물 {len(chars)}명의 목소리를 설계하는 중")
    system = """너는 드라마 캐스팅 디렉터 겸 음성 감독이다. 대본과 인물 설정을 읽고 인물마다 ElevenLabs 목소리 디자인용 설명을 쓴다.
- 대표 기본값(반드시): 모든 인물은 20대 초중반의 젊은 목소리, 사람처럼 자연스럽고(AI 티 없음) 나긋하고 부드러운 목소리다.
  특히 문장 끝음 처리를 사람답게: 마지막 음절이 자연스럽게 내려가며 살짝 흐려지거나 숨이 섞인다(질문만 살짝 올림). 뚝 끊기거나 평평하거나 기계적인 끝음 금지.
  설정상 나이가 많아 보여도 중후·굵은·허스키·걸걸한 목소리로 쓰지 않는다(deep, husky, raspy, mature, middle-aged, narrator 같은 말 금지).
- voice_description: 영어 200~500자. 기본값 위에 이 인물만의 것: 성별, 높낮이(조금 높게/조금 낮게), 밝기, 말 속도, 그리고 이 인물의 감정선
  (대본에서 이 인물이 주로 지나가는 감정, 예: 떨리지만 다짐하는, 장난스럽다가 진지해지는)과 감정 표현 습관. 녹음 품질 "clean close-mic studio recording".
  실존 인물·배우·가수 이름은 쓰지 않는다. 인물끼리는 높이·밝기·속도·감정 습관으로 구별한다(나이·굵기로 구별하지 않는다).
- sample_text: 그 인물이 대본에서 할 법한 한국어 대사 130~250자. 감정이 두세 번 바뀌게(설렘→긴장→다짐 등) 써서 목소리 폭을 들을 수 있게.
- singing_hint: 노래 장면이 있다면 어울리는 노래 음색 한 줄(한국어). 없으면 빈 문자열.
답 형식: <json>{"voices": [{"entry_id": "", "name": "", "voice_description": "", "sample_text": "", "singing_hint": ""}]}</json>"""
    user = (f"[대표 지시 — 최우선으로 반영]\n{p['hint']}\n\n" if p.get("hint") else "") + f"시리즈: {title}\n\n[인물]\n" + json.dumps([{k: c.get(k) for k in ("entry_id", "name", "summary", "description", "details")} for c in chars], ensure_ascii=False) \
        + "\n\n[대본 앞부분]\n" + "\n\n".join(f"{s['number']}화 {s.get('title') or ''}\n{s.get('text') or ''}" for s in cast.get("scripts") or [])[:40000]
    text, _ = claude("claude-opus-5-5", system, user, max_tokens=8000, stage="other", note=f"시리즈 목소리 설계: {title}")
    voices = (safe_json(text) or {}).get("voices") or []
    if not voices:   # 답이 잘리거나 형식이 깨졌으면 한 번 더(짧게)
        text, _ = claude("claude-opus-5-5", system + "\n답은 <json>…</json> 하나로만, 인물마다 voice_description 300자 이내로 짧게.", user,
                         max_tokens=8000, stage="other", note=f"시리즈 목소리 설계(형식 재요청): {title}")
        voices = (safe_json(text) or {}).get("voices") or []
    if not voices:
        raise RuntimeError(f"작가실(Claude)이 목소리 설계 답을 형식대로 주지 않았습니다(두 번 시도). 다시 시도하면 대부분 해결됩니다. 답 앞부분: {text[:150]}")
    ids = {c["entry_id"] for c in chars}
    made = []
    for v in voices:
        if v.get("entry_id") not in ids:   # 번호를 잘못 적었으면 이름으로 찾는다
            hit = [c for c in chars if c.get("name") == v.get("name")]
            if len(hit) == 1:
                v["entry_id"] = hit[0]["entry_id"]
        if v.get("entry_id") not in ids or len(v.get("voice_description") or "") < 20:
            continue
        sample = (v.get("sample_text") or "").strip()
        if len(sample) < 100:
            sample = (sample + " " + "오늘은 정말 긴 하루였어요. 그래도 끝까지 해낼 거예요. 지켜봐 주세요.")[:300]
        desc = v["voice_description"] + (f"\n[노래] {v['singing_hint']}" if v.get("singing_hint") else "")
        did = rpc("agent_add_voice_design3", p_token=TOKEN, p_entry=v["entry_id"], p_description=desc[:1000], p_sample=sample,
                  p_auto=bool(p.get("auto")), p_force=bool(p.get("force")))
        rpc("agent_add_task", p_token=TOKEN, p={"kind": "voice_design", "payload": {"design_id": did}})
        made.append(v.get("name") or "")
    if not made:
        raise RuntimeError("작가실 답에서 이 인물들의 목소리 설계를 찾지 못했습니다(인물 이름·번호 불일치). 다시 시도해 주세요")
    notify(f"「{title}」 목소리 후보 준비 시작", f"{', '.join(made)} — " + ("추천 목소리(후보 1번)를 바로 바이블에 넣습니다. 바이블 → 목소리에서 다른 후보로 바꿀 수 있습니다" if p.get("auto") else "몇 분 뒤 바이블 탭에서 인물별 후보 3개를 듣고 골라 주세요"))
    return f"인물 {len(made)}명 목소리 설계 → 후보 만들기 시작: {', '.join(made)}"


@task("voice_save")
def t_voice_save(t):
    did = (t.get("payload") or {}).get("design_id")
    d = rpc("agent_get_voice_design", p_token=TOKEN, p_id=did)
    if not d or not d.get("chosen_generated_id"):
        if d:
            rpc("agent_update_voice_design", p_token=TOKEN, p_id=did, p={"status": "failed", "error": "고른 목소리가 없습니다"})
        raise RuntimeError("고른 목소리가 없습니다")
    vid = _voice_save_design(d)
    if d.get("auto"):   # 추천 목소리를 대표가 다른 후보로 바꾼 것 → 바로 바이블에 반영하고 생성 전 컷의 대사 미리 듣기도 새 목소리로
        rpc("agent_voice_link", p_token=TOKEN, p_design=did, p_force=True)
        return f"{d['entry_name']} 목소리를 다른 후보로 바꿔 바이블에 반영 ({vid})"
    return f"{d['entry_name']} 목소리 저장 ({vid})"


def _voice_save_design(d):
    did = d["id"]
    progress(f"{d['entry_name']} 목소리를 ElevenLabs에 저장하는 중")
    desc = voice_desc(d["description"])
    if len(desc) < 20:
        desc = (desc + " — NYX WHITE 드라마 캐릭터 목소리")[:1000]
    try:
        data = el_json("/v1/text-to-voice", {
            "voice_name": f"{d['entry_name']} · {d.get('series_title') or 'NYX'}"[:100], "voice_description": desc[:1000],
            "generated_voice_id": d["chosen_generated_id"],
            "labels": {"project": "NYX WHITE", "character": d["entry_name"][:30]},
            "played_not_selected_voice_ids": [p["generated_voice_id"] for p in d.get("previews") or []
                                              if p.get("generated_voice_id") and p["generated_voice_id"] != d["chosen_generated_id"]]})
    except Exception as e:
        rpc("agent_update_voice_design", p_token=TOKEN, p_id=did, p={"status": "failed", "error": str(e)[:500]})
        raise
    rpc("agent_update_voice_design", p_token=TOKEN, p_id=did, p={"status": "saved", "voice_id": data["voice_id"]})
    return data["voice_id"]


# ---------------- 편집실: 타임라인 조립(ffmpeg) · 말로 편집(Claude)
def tl_layout(tl):
    """타임라인 계산: 클립마다 시작 위치, 전체 길이, 자막의 절대 시간."""
    t, out = 0.0, []
    for c in tl.get("clips") or []:
        gap = max(0.0, float(c.get("gap") or 0))
        a, b = float(c.get("in") or 0), float(c.get("out") or 0)
        if b - a < 0.2:
            continue
        t += gap
        out.append({**c, "start": round(t, 3), "dur": round(b - a, 3)})
        t += b - a
    pos = {c["id"]: c for c in out}
    subs = []
    for s in tl.get("subs") or []:
        if not (s.get("text") or "").strip():
            continue
        if s.get("clip_id"):
            c = pos.get(s["clip_id"])
            if not c:
                continue
            st, en = c["start"] + max(0.0, float(s.get("rs") or 0)), c["start"] + min(c["dur"], float(s.get("re") or c["dur"]))
        else:
            st, en = float(s.get("start") or 0), float(s.get("end") or 0)
        if en - st >= 0.3:
            subs.append({"start": round(st, 3), "end": round(min(en, t), 3), "text": s["text"].strip()})
    return out, round(t, 3), sorted(subs, key=lambda x: x["start"])


def tl_extras(tl, clips, total):
    """덮는 쇼트(위층 화면)와 내레이션의 절대 위치. 주 화면 클립이 빠지거나 잘리면 그 안으로 맞춘다."""
    pos = {c["id"]: c for c in clips}
    covers, vo = [], []
    for o in tl.get("covers") or []:
        c = pos.get(o.get("clip_id"))
        if not c or not o.get("take_id"):
            continue
        at = max(0.0, float(o.get("at") or 0))
        ln = min(float(o.get("len") or 0), c["dur"] - at)
        if ln >= 0.3:
            covers.append({**o, "start": round(c["start"] + at, 3), "dur": round(ln, 3)})
    for v in tl.get("vo") or []:
        c = pos.get(v.get("clip_id"))
        if not c or not v.get("path"):
            continue
        st = c["start"] + max(0.0, float(v.get("at") or 0))
        if st < total - 0.2:
            vo.append({**v, "start": round(st, 3)})
    return covers, vo


def ts(sec, vtt=False):
    ms = int(round(sec * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d}{'.' if vtt else ','}{ms:03d}"


def write_subs(subs, srt, vtt):
    with open(srt, "w", encoding="utf-8") as f:
        for i, s in enumerate(subs, 1):
            f.write(f"{i}\n{ts(s['start'])} --> {ts(s['end'])}\n{s['text']}\n\n")
    with open(vtt, "w", encoding="utf-8") as f:
        f.write("WEBVTT\n\n")
        for s in subs:
            f.write(f"{ts(s['start'], True)} --> {ts(s['end'], True)}\n{s['text']}\n\n")


INTRO_SYSTEM = """너는 한국 드라마 편집 감독이다. 영상 위에 새길 '소개자막'을 정한다. 대사 자막과는 따로 나오는 글자다.
두 종류만 쓴다.
1) person(인물 소개): 이름 있는 주요 인물이 이 화에서 처음 화면에 나올 때 한 번. title = 소속·직함·관계(예: "태강그룹 회장", "서아의 비서", "고3"), name = 이름(예: "박서아").
   - [인물] 목록에 소개 문구(intro)가 있으면 title은 그 문구를 글자 그대로 쓴다.
   - 없으면 대본에서 확인되는 소속·직함·관계만 짧게(12자 안쪽). 대본에 근거가 없으면 지어내지 말고 title은 빈 문자열(이름만).
   - 엑스트라·이름 없는 인물(행인, 직원1 등)은 넣지 않는다. 한 인물은 한 번만.
   - 그 인물이 실제로 보이는 첫 클립(clip 요약·대사 기준)에 넣는다.
2) time(시점·장소): 대본 씬 머리나 지문에 시간 이동이 분명히 적힌 곳만 — 회상·과거("3년 전", "2009년 여름"), 다시 현재로("현재"), "같은 시각", "다음 날 아침" 같은 것. 장소가 함께 중요하면 붙인다(예: "같은 시각, 태강그룹 회장실"). 그냥 장면이 바뀌는 곳에는 넣지 않는다. 짧게(16자 안쪽).
at = 그 클립 시작에서 몇 초 뒤에 띄울지(보통 person 0.4~1.0, time 0.2~0.5). len = 보이는 시간(person 2.8~3.5, time 2.2~3.0).
같은 클립에 time과 person이 같이 오면 time을 먼저(at 작게), person은 time이 끝난 뒤로.
답 형식: <json>{"items": [{"kind": "person", "clip_id": "", "name": "", "title": "", "at": 0.6, "len": 3.2, "why": "첫 등장"}, {"kind": "time", "clip_id": "", "text": "3년 전", "at": 0.2, "len": 2.6, "why": "S#4 회상"}]}</json>"""


def intro_plan_items(ep_id, clips_info, hint=None):
    """소개자막(인물 소개·시점 자막) 자리 잡기. clips_info: [{clip_id, code, scene_no, dur, dialogue, summary}] (타임라인 순서)."""
    ctx = rpc("agent_context", p_token=TOKEN, p_episode=ep_id) or {}
    text = ((ctx.get("script") or {}).get("content") or "").strip()
    ser = (ctx.get("series") or {}).get("id")
    chars = (rpc("agent_intro_chars", p_token=TOKEN, p_series=ser) or []) if ser else []
    if not clips_info:
        return []
    table = [{"clip_id": c["clip_id"], "code": c.get("code"), "scene": c.get("scene_no"), "sec": round(float(c.get("dur") or 0), 1),
              "summary": (c.get("summary") or "")[:160], "dialogue": (c.get("dialogue") or "")[:200]} for c in clips_info]
    user = (f"[대표 지시 — 최우선]\n{hint}\n\n" if hint else "") \
        + "[인물 — intro가 있으면 title로 그대로]\n" + json.dumps([{k: x.get(k) for k in ("name", "summary", "intro", "same_as")} for x in chars], ensure_ascii=False) \
        + "\n\n[타임라인 클립(순서대로)]\n" + json.dumps(table, ensure_ascii=False) \
        + "\n\n[확정 대본]\n" + (text[:50000] or "(대본 없음 — 클립 요약·대사로 판단)")
    out, _ = claude("claude-opus-5-5", INTRO_SYSTEM, user, max_tokens=4000, stage="director", episode_id=ep_id, note="소개자막 자리 잡기")
    j = safe_json(out) or {}
    if "items" not in j:
        raise RuntimeError(f"소개자막 답을 형식대로 받지 못했습니다(다시 시도하면 대부분 해결): {out[:150]}")
    dur = {c["clip_id"]: float(c.get("dur") or 0) for c in clips_info}
    intro_of = {(x.get("name") or "").strip(): (x.get("intro") or "").strip() for x in chars}
    items, seen = [], set()
    for it in j.get("items") or []:
        cid, kind = it.get("clip_id"), it.get("kind")
        if cid not in dur or kind not in ("person", "time"):
            continue
        d = dur[cid]
        at = max(0.0, min(float(it.get("at") or 0.5), max(0.0, d - 1.2)))
        ln = max(1.2, min(float(it.get("len") or 3), 4.5))
        x = {"id": "i" + uuid.uuid4().hex[:7], "clip_id": cid, "kind": kind, "at": round(at, 2), "len": round(ln, 2)}
        if kind == "person":
            name = (it.get("name") or "").strip()
            if not name or name in seen:
                continue
            seen.add(name)
            x["name"] = name[:20]
            x["title"] = (intro_of.get(name) or (it.get("title") or "").strip())[:30]
        else:
            tx = (it.get("text") or "").strip()
            if not tx:
                continue
            x["text"] = tx[:30]
        items.append(x)
    return items


def tl_intros(tl, clips, total):
    """소개자막의 절대 시간(주 화면 클립에 붙어 함께 움직인다)."""
    pos = {c["id"]: c for c in clips}
    out = []
    for i in tl.get("intros") or []:
        c = pos.get(i.get("clip_id"))
        if not c:
            continue
        st = c["start"] + max(0.0, float(i.get("at") or 0))
        en = min(total, st + max(0.5, float(i.get("len") or 3)))
        if en - st < 0.5:
            continue
        if i.get("kind") == "time":
            if (i.get("text") or "").strip():
                out.append({"kind": "time", "start": st, "end": en, "text": i["text"].strip()})
        elif (i.get("name") or "").strip():
            out.append({"kind": "person", "start": st, "end": en, "name": i["name"].strip(), "title": (i.get("title") or "").strip()})
    return sorted(out, key=lambda x: x["start"])


def write_intros_ass(items, path, W, H):
    """소개자막 → ASS(위치·크기를 대사 자막과 다르게). 인물: 왼쪽 아래(대사 자막보다 위) 2줄, 시점: 위 가운데."""
    font = "Apple SD Gothic Neo" if PLATFORM == "mac" else ("Malgun Gothic" if PLATFORM == "windows" else "Noto Sans CJK KR")
    m = min(W, H)
    big, small, tsz = max(16, int(m * 0.062)), max(11, int(m * 0.036)), max(14, int(m * 0.048))
    ml, mv, mt = int(W * 0.06), int(H * (0.36 if H > W else 0.22)), int(H * 0.07)   # 세로 화면은 대사 자막이 커서 더 위로
    esc_ = lambda t: t.replace("\\", "").replace("{", "(").replace("}", ")").replace("\n", " ")
    with open(path, "w", encoding="utf-8") as f:
        f.write(f"[Script Info]\nScriptType: v4.00+\nPlayResX: {W}\nPlayResY: {H}\nWrapStyle: 2\nScaledBorderAndShadow: yes\n\n"
                "[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
                f"Style: Person,{font},{big},&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,1,0,0,0,100,100,0,0,1,{max(1, m // 300)},{max(1, m // 400)},1,{ml},{ml},{mv},1\n"
                f"Style: Time,{font},{tsz},&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,1,0,0,0,100,100,1,0,1,{max(1, m // 300)},{max(1, m // 400)},8,{ml},{ml},{mt},1\n\n"
                "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n")
        for x in items:
            a, b = ts(x["start"]).replace(",", ".")[1:-1], ts(x["end"]).replace(",", ".")[1:-1]
            if x["kind"] == "time":
                f.write(f"Dialogue: 0,{a},{b},Time,,0,0,0,,{{\\fad(300,300)}}{esc_(x['text'])}\n")
            else:
                top = f"{{\\fs{small}\\b0}}{esc_(x['title'])}\\N{{\\fs{big}\\b1}}" if x.get("title") else ""
                f.write(f"Dialogue: 0,{a},{b},Person,,0,0,0,,{{\\fad(300,300)}}{top}{esc_(x['name'])}\n")


# ── 자막 말에 맞추기(대표 요청 12/22): 영상 소리를 받아써서 단어 시각에 자막을 맞추고, 넷플릭스처럼 한 줄씩 나눈다 ──
SUB_PUNCT = ".,?!…~·;:'\"“”‘’()[]「」『』-—"


def sub_chunks(text, maxc):
    """대사를 한 줄 분량으로 나눈다: 줄 길이를 고르게, 문장부호 뒤에서 끊는 것을 우선. 낱말 하나가 너무 길면 그대로 둔다."""
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    if len(text) <= maxc:
        return [text] if text else []
    toks = text.split(" ")
    n = len(toks)
    # best[i] = (비용, 앞 끊는 위치): toks[:i]를 줄로 나눈 가장 좋은 방법
    best = [(0.0, -1)] + [(float("inf"), -1)] * n
    for i in range(1, n + 1):
        for k in range(i - 1, -1, -1):
            line = " ".join(toks[k:i])
            if len(line) > maxc and i - k > 1:
                break
            cost = best[k][0] + (maxc - len(line)) ** 2 + 40   # 줄 수가 적을수록, 줄이 꽉 찰수록 좋음
            if i < n and not re.search(r"[.?!…,~]$", toks[i - 1]):
                cost += 30   # 문장부호가 아닌 곳에서 끊으면 조금 감점
            if len(line) <= 2 and n > 1:
                cost += 200   # 한두 글자 줄은 피한다
            if cost < best[i][0]:
                best[i] = (cost, k)
    out, i = [], n
    while i > 0:
        k = best[i][1]
        out.append(" ".join(toks[k:i]))
        i = k
    return out[::-1]


def sub_norm(ch):
    return ch if (ch.isalnum() and ch not in SUB_PUNCT) else ""


def sub_align(lines, words, dur, maxc):
    """대사 줄(글자)과 받아쓴 단어(시각)를 글자 단위로 맞춰, 한 줄 조각마다 [시작, 끝]을 돌려준다."""
    import difflib
    heard, htime = [], []
    for w in words:
        cs = [c for c in str(w.get("w") or "") if sub_norm(c)]
        if not cs:
            continue
        s0, e0 = float(w.get("s") or 0), float(w.get("e") or 0)
        step = max(0.0, e0 - s0) / len(cs)
        for i, c in enumerate(cs):
            heard.append(c.lower())
            htime.append((s0 + i * step, s0 + (i + 1) * step))
    chunks, script, owner = [], [], []
    for li, ln in enumerate(lines):
        for piece in sub_chunks(ln["text"], maxc):
            ci = len(chunks)
            chunks.append({"line": li, "text": piece, "s": None, "e": None, "n": 0, "m": 0})
            for c in piece:
                if sub_norm(c):
                    script.append(c.lower())
                    owner.append(ci)
    if not chunks:
        return [], 0.0
    hit = {}
    if heard and script:
        sm = difflib.SequenceMatcher(None, script, heard, autojunk=False)
        for a, b, n in sm.get_matching_blocks():
            if n < 2:   # 한 글자만 우연히 같은 것은 믿지 않는다
                continue
            for k in range(n):
                hit[a + k] = b + k
    for si, ci in enumerate(owner):
        chunks[ci]["n"] += 1
        if si in hit:
            st_, en_ = htime[hit[si]]
            c = chunks[ci]
            c["m"] += 1
            c["s"] = st_ if c["s"] is None else min(c["s"], st_)
            c["e"] = en_ if c["e"] is None else max(c["e"], en_)
    ratio = len(hit) / max(1, len(script))
    # 시간이 거꾸로 가는 조각(잘못 맞춘 것)은 못 맞춘 것으로 보고 앞뒤 사이에서 다시 나눈다
    last = -1.0
    for c in chunks:
        if c["s"] is not None and c["m"] < max(2, c["n"] * 0.5):   # 조각 글자의 절반도 못 맞췄으면 그 시각은 믿지 않는다
            c["s"] = c["e"] = None
        if c["s"] is None:
            continue
        if c["s"] < last - 0.05 or c["e"] < c["s"]:
            c["s"] = c["e"] = None
            continue
        last = c["e"]
    # 못 맞춘 조각: 앞뒤 맞춘 조각 사이를 글자 수 비율로 나눈다(둘 다 없으면 원래 줄 시간 안에서)
    i = 0
    while i < len(chunks):
        if chunks[i]["s"] is not None:
            i += 1
            continue
        j = i
        while j < len(chunks) and chunks[j]["s"] is None:
            j += 1
        left = chunks[i - 1]["e"] if i > 0 else None
        right = chunks[j]["s"] if j < len(chunks) else None
        if left is None:
            left = float(lines[chunks[i]["line"]].get("rs") or 0)
        if right is None:
            right = max(left + 0.8 * (j - i), float(lines[chunks[j - 1]["line"]].get("re") or dur))
        span = max(0.1, right - left)
        tot = sum(max(1, len(chunks[k]["text"])) for k in range(i, j))
        t0 = left
        for k in range(i, j):
            ln_ = span * max(1, len(chunks[k]["text"])) / tot
            chunks[k]["s"], chunks[k]["e"] = t0, t0 + ln_
            t0 += ln_
        i = j
    # 읽을 시간: 최소 0.8초, 말이 끝나도 0.2초 더(다음 자막 직전까지), 겹치지 않게
    for k, c in enumerate(chunks):
        nxt = chunks[k + 1]["s"] if k + 1 < len(chunks) else dur
        c["s"] = max(0.0, min(c["s"], dur - 0.3))
        c["e"] = min(max(c["e"] + 0.2, c["s"] + 0.8), nxt - 0.04 if nxt > c["s"] + 0.3 else c["e"] + 0.2, dur)
        if c["e"] <= c["s"] + 0.2:
            c["e"] = min(dur, c["s"] + 0.5)
    return chunks, ratio


@task("sub_sync")
def t_sub_sync(t):
    p = t.get("payload") or {}
    ed = rpc("agent_get_edit", p_token=TOKEN, p_project=p["project_id"]) or {}
    proj = ed.get("project") or {}
    tl = proj.get("timeline") or {}
    takes = ed.get("takes") or {}
    clips, total, _ = tl_layout({**tl, "clips": [c for c in tl.get("clips") or [] if c.get("take_id") in takes]})
    subs = tl.get("subs") or []
    by_clip = {}
    for s in subs:
        if s.get("clip_id") and (s.get("text") or "").strip():
            by_clip.setdefault(s["clip_id"], []).append(s)
    todo = [c for c in clips if by_clip.get(c["id"])]
    if not todo:
        raise RuntimeError("맞출 자막이 없습니다 — 컷에 붙은 자막이 있어야 합니다('자막 대사로 다시 만들기'로 먼저 만들어 주세요)")
    ep = (ed.get("episode") or {}).get("id") or t.get("episode_id")
    ctx = rpc("agent_context", p_token=TOKEN, p_episode=ep) or {}
    work = os.path.join(HOME, "work", f"subsync_{t['id']}")
    os.makedirs(work, exist_ok=True)
    new, n_lines, rates, secs, failed = [], 0, [], 0.0, []
    try:
        W, H = None, None
        for i, c in enumerate(todo):
            tk = takes[c["take_id"]]
            progress(f"자막 맞추기 {i + 1}/{len(todo)}: {tk.get('code') or '컷'} 소리 받아쓰는 중")
            lines = sorted(by_clip[c["id"]], key=lambda x: float(x.get("rs") or 0))
            n_lines += len(lines)
            try:
                src = retime_src(take_source(c["take_id"], tk), c.get("speed"), work)
                if W is None:
                    W, H = video_size(src)
                maxc = 20 if W >= H else 12   # 가로 영상 20자 · 세로 영상 12자 안팎이면 한 줄에 들어간다
                wav = os.path.join(work, f"{i}.wav")
                ff("-ss", f"{float(c['in']):.3f}", "-t", f"{float(c['out']) - float(c['in']):.3f}", "-i", src, "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", wav)
                _, words = stt_words(wav, setting(ctx, "generation", "stt_model", "scribe_v1"))
                secs += c["dur"]
                chunks, ratio = sub_align(lines, words, c["dur"], maxc)
                rates.append(ratio)
            except Exception as ex:   # 소리를 못 받으면 원래 줄 시간 안에서 글자 수 비율로만 나눈다
                log(f"자막 맞추기: {tk.get('code')} 받아쓰기 실패 → 글자 수로만 나눔: {ex}")
                failed.append(f"{tk.get('code') or '?'}: {str(ex)[:140]}")
                maxc = 20 if (W or 1) >= (H or 0) else 12
                chunks, _ = sub_align(lines, [], c["dur"], maxc)
            for ch in chunks:
                base = lines[ch["line"]]
                new.append({"id": "s" + uuid.uuid4().hex[:7], "clip_id": c["id"], "rs": round(ch["s"], 3), "re": round(ch["e"], 3),
                            "text": ch["text"], "synced": True, "from": base.get("id")})
    finally:
        shutil.rmtree(work, ignore_errors=True)
    if secs:
        log_cost("audio", "elevenlabs", "speech-to-text", {"seconds": round(secs, 1)}, episode_id=ep, outcome="success", note="자막 말에 맞추기 받아쓰기")
    if failed and len(failed) == len(todo):   # 하나도 못 들었으면 짐작으로 덮어쓰지 않는다
        raise RuntimeError(f"영상 소리를 받아쓰지 못했습니다 — 자막은 그대로 두었습니다. 원인: {failed[0]}")
    synced_ids = {c["id"] for c in todo}
    tl["subs_before_sync"] = subs   # 되돌리기용
    tl["subs"] = [s for s in subs if s.get("clip_id") not in synced_ids] + new
    rpc("agent_save_edit", p_token=TOKEN, p_project=p["project_id"], p_timeline=tl)
    avg = round(100 * sum(rates) / len(rates)) if rates else 0
    return (f"자막 {n_lines}줄 → 한 줄 자막 {len(new)}개로 말에 맞춤(컷 {len(todo)}개 · 받아쓰기와 대사 일치 {avg}%)"
            + (f" · 소리를 못 받은 컷 {len(failed)}개는 글자 수로 나눔(예: {failed[0]})" if failed else ""))

# ---------------- 대사 한 문장 다시 녹음(12/22 대표 요청): 영상은 그대로, 틀린 발음이 든 문장 소리만 바꾼다
# 1) 컷 원본 소리 → 대사만(Voice Isolator, 캐시) → 받아쓰기(단어·시각)로 틀린 말이 든 문장 찾기
# 2) 그 컷 대사 소리로 목소리를 바로 복제(ElevenLabs 즉석 복제) → 고친 문장을 읽힘
# 3) 새 문장을 단어마다 원래 그 단어 시각에 맞춰 늘이거나 줄임(입 모양 맞추기) · 높이·크기를 원래에 맞춤
# 4) 그 문장 구간만 바꿔 끼움(앞뒤는 원래 소리 그대로, 이음매 25ms) → 다시 받아쓰기로 검사(고친 말이 들리는지 · 단어 시작이 1프레임 안인지)
# 5) 통과한 후보만 새 테이크(model 'line_fix')로 올리고, 편집 탭에서 대표가 들어 보고 고른다(되돌리기 가능)
LF_TRIES = 3


def lf_norm(s):
    return re.sub(r"[^0-9A-Za-z가-힣]", "", s or "")


def lf_wav_mono16(path):
    """16kHz 모노 wav → 숫자 목록(-1~1)."""
    import wave, array
    with wave.open(path, "rb") as w:
        n = w.getnframes()
        a = array.array("h", w.readframes(n))
    return [x / 32768.0 for x in a]


def lf_f0(samples, sr=16000):
    """목소리 높이(Hz) 중앙값 — 자기상관. 말소리 구간만. 못 재면 0."""
    fl, hop = 1024, 512
    lo, hi = sr // 400, sr // 70
    vals = []
    for st in range(0, max(0, len(samples) - fl), hop):
        fr = samples[st:st + fl]
        en = sum(x * x for x in fr)
        if en < 0.02 * fl * 0.01:   # 너무 작은 소리(쉼)는 건너뜀
            continue
        cs = []
        for lag in range(lo, hi):
            c = 0.0
            for i in range(0, fl - lag, 2):
                c += fr[i] * fr[i + lag]
            cs.append(c * 2 / en)
        best = max(cs) if cs else 0
        if best > 0.45:
            # 옥타브 실수 막기: 가장 높은 봉우리가 아니라, 그 85% 이상인 첫 봉우리(가장 짧은 주기)를 고른다
            for k in range(1, len(cs) - 1):
                if cs[k] >= 0.85 * best and cs[k] >= cs[k - 1] and cs[k] >= cs[k + 1]:
                    vals.append(sr / (lo + k))
                    break
    if not vals:
        return 0.0
    vals.sort()
    return vals[len(vals) // 2]


def lf_rms(samples):
    v = [x for x in samples if abs(x) > 0.003]
    return (sum(x * x for x in v) / len(v)) ** 0.5 if v else 0.0


def lf_jamo(t):
    """한글을 자모로 풀어 비교(계심↔계집처럼 받침 하나 다른 말을 찾으려고)."""
    CHO = "ㄱㄲㄴㄷㄸㄹㅁㅂㅃㅅㅆㅇㅈㅉㅊㅋㅌㅍㅎ"
    JUNG = "ㅏㅐㅑㅒㅓㅔㅕㅖㅗㅘㅙㅚㅛㅜㅝㅞㅟㅠㅡㅢㅣ"
    JONG = " ㄱㄲㄳㄴㄵㄶㄷㄹㄺㄻㄼㄽㄾㄿㅀㅁㅂㅄㅅㅆㅇㅈㅊㅋㅌㅍㅎ"
    out = ""
    for ch in t:
        o = ord(ch) - 0xAC00
        if 0 <= o < 11172:
            out += CHO[o // 588] + JUNG[(o % 588) // 28] + JONG[o % 28].strip()
        else:
            out += ch
    return out


def lf_best(chars, target):
    """chars(글자 목록)에서 target과 가장 비슷한 같은 길이 구간 → (시작, 비율). 정확히 있으면 1.0."""
    import difflib
    n, tj = len(target), lf_jamo(target)
    best, bk = 0.0, -1
    for k in range(0, max(0, len(chars) - n) + 1):
        w = "".join(chars[k:k + n])
        r = 1.0 if w == target else difflib.SequenceMatcher(None, lf_jamo(w), tj).ratio()
        if r > best + 1e-9:
            best, bk = r, k
    return bk, best


def lf_sentence(words, old, near=""):
    """받아쓴 단어들에서 old가 든 자리 → (문장 첫 단어, 끝 단어, old가 걸친 단어들). 못 찾으면 None.
    받아쓰기가 조금 다르게 들었으면(계심↔계집) 자모가 가장 비슷한 자리(55% 이상)."""
    target = lf_norm(old)
    if not target or not words:
        return None
    flat, owner = [], []
    for i, w in enumerate(words):
        for ch in lf_norm(w["w"]):
            flat.append(ch)
            owner.append(i)
    k, r = lf_best(flat, target)
    if k < 0 or r < 0.55:
        return None
    if near:   # 같은 말이 여러 번 나오면: 대표가 말한 문장(near)과 가장 비슷한 자리
        import difflib
        n_ = len(target)
        cand = []
        for k2 in range(0, len(flat) - n_ + 1):
            w2 = "".join(flat[k2:k2 + n_])
            r2 = 1.0 if w2 == target else difflib.SequenceMatcher(None, lf_jamo(w2), lf_jamo(target)).ratio()
            if r2 >= r - 0.01:
                i0, i1 = owner[k2], owner[k2 + n_ - 1]
                ctx_ = " ".join(w["w"] for w in words[i0:i1 + 1 + max(1, len(near.split()) - 1)])   # 그 말부터 near 길이만큼
                cand.append((difflib.SequenceMatcher(None, lf_norm(ctx_), lf_norm(near)).ratio(), k2))
        if cand:
            k = max(cand)[1]
    hit = sorted(set(owner[k:k + len(target)]))
    a, b = hit[0], hit[-1]
    end_p = re.compile(r"[.?!…~]$")
    while a > 0 and words[a]["s"] - words[a - 1]["e"] < 0.35 and not end_p.search(words[a - 1]["w"]) and b - a < 14:
        a -= 1
    while b < len(words) - 1 and words[b + 1]["s"] - words[b]["e"] < 0.35 and not end_p.search(words[b]["w"]) and b - a < 14:
        b += 1
    return a, b, hit


def lf_replace(text, old, new):
    """문장 text 안의 old(또는 받아쓰기가 비슷하게 들은 말)를 new로. 띄어쓰기·조사·다른 글자는 그대로."""
    if old in text:
        return text.replace(old, new, 1)
    pos = [i for i, ch in enumerate(text) if lf_norm(ch)]
    chars = [text[i] for i in pos]
    k, r = lf_best(chars, lf_norm(old))
    if k < 0 or r < 0.55:
        raise RuntimeError(f"문장에서 '{old}' 자리를 찾지 못했습니다: {text}")
    a_, b_ = pos[k], pos[k + len(lf_norm(old)) - 1]
    return text[:a_] + new + text[b_ + 1:]


def lf_same(heard, want):
    """들린 문장이 고친 문장과 같은가: 글자(음절) 수가 정확히 같고(입 모양 박자) 글자가 85% 이상 같아야 한다.
    예: '계집집이기에'처럼 한 글자라도 붙으면 탈락. → (통과, 이유)"""
    import difflib
    h, w = lf_norm(heard), lf_norm(want)
    if len(h) != len(w):
        return False, f"글자 수가 다름({len(h)}자 · 고친 문장 {len(w)}자)"
    r = difflib.SequenceMatcher(None, h, w).ratio()
    return (r >= 0.85), f"글자 {round(r * 100)}% 같음"


def el_multipart(fields, files):
    boundary = "----nyx" + uuid.uuid4().hex
    body = b""
    for k, v in fields:
        body += f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
    for k, fn, ctype, data in files:
        body += f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"; filename="{fn}"\r\nContent-Type: {ctype}\r\n\r\n'.encode() + data + b"\r\n"
    return body + f"--{boundary}--\r\n".encode(), f"multipart/form-data; boundary={boundary}"


def el_clone(sample_path, name):
    """ElevenLabs 즉석 목소리 복제 → voice_id. 다 쓰면 el_voice_delete로 지운다(목소리 칸이 한정)."""
    with open(sample_path, "rb") as f:
        data = f.read()
    body, ct = el_multipart([("name", name), ("description", "NYX 대사 고치기 임시 목소리(자동 삭제)"), ("remove_background_noise", "false")],
                            [("files", "sample.mp3", "audio/mpeg", data)])
    req = urllib.request.Request("https://api.elevenlabs.io/v1/voices/add", data=body, method="POST",
                                 headers={"xi-api-key": el_key(), "Content-Type": ct})
    try:
        with urllib.request.urlopen(req, timeout=180) as r:
            return json.loads(r.read())["voice_id"]
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"그 컷 목소리 복제 실패 {e.code}: {e.read()[:240]!r} — ElevenLabs 요금제에 '목소리 복제(Instant Voice Cloning)'가 있어야 합니다") from None


def el_voice_delete(vid):
    try:
        req = urllib.request.Request(f"https://api.elevenlabs.io/v1/voices/{vid}", method="DELETE", headers={"xi-api-key": el_key()})
        with urllib.request.urlopen(req, timeout=60) as r:
            r.read()
    except Exception as ex:
        log(f"임시 목소리 지우기 실패 {vid}: {ex}")


def lf_tts(vid, text, seed):
    body = {"text": text, "model_id": "eleven_multilingual_v2", "seed": seed,
            "voice_settings": {"stability": 0.45, "similarity_boost": 0.95, "style": 0.25, "use_speaker_boost": True}}
    req = urllib.request.Request(f"https://api.elevenlabs.io/v1/text-to-speech/{vid}?output_format=mp3_44100_128", data=json.dumps(body).encode(),
                                 method="POST", headers={"xi-api-key": el_key(), "Content-Type": "application/json", "Accept": "audio/mpeg"})
    try:
        with urllib.request.urlopen(req, timeout=180) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"문장 읽기 실패 {e.code}: {e.read()[:200]!r}") from None


def lf_has_filter(name):
    if name not in FFMPEG.setdefault("filters", {}):
        r = subprocess.run([ffmpeg(), "-hide_banner", "-filters"], capture_output=True, timeout=60)
        FFMPEG["filters"][name] = (" " + name + " ").encode() in (r.stdout or b"")
    return FFMPEG["filters"][name]


def lf_stretch(src, dst, ratio):
    """길이만 ratio배로(음높이 유지). rubberband가 있으면 그것, 없으면 atempo."""
    tempo = 1.0 / ratio
    if lf_has_filter("rubberband"):
        af = f"rubberband=tempo={tempo:.5f}:transients=smooth:formant=preserved"
    else:
        parts, t_ = [], tempo
        while t_ > 2.0:
            parts.append("atempo=2.0"); t_ /= 2.0
        while t_ < 0.5:
            parts.append("atempo=0.5"); t_ /= 0.5
        parts.append(f"atempo={t_:.5f}")
        af = ",".join(parts)
    ff("-i", src, "-af", af, "-ar", "48000", "-ac", "1", "-c:a", "pcm_s16le", dst)


def lf_fit(new_wav, nw, ow, work, tag):
    """새 문장(new_wav, 단어 nw)을 원래 단어 시각(ow)에 맞춰 단어마다 늘이거나 줄여 이어 붙인다 → (wav, 최대 배율)."""
    ob = [w["s"] for w in ow] + [ow[-1]["e"]]
    nb = [w["s"] for w in nw] + [nw[-1]["e"]]
    segs, worst = [], 1.0
    for k in range(len(ow)):
        olen, nlen = ob[k + 1] - ob[k], nb[k + 1] - nb[k]
        if olen <= 0.02 or nlen <= 0.02:
            raise RuntimeError("단어 길이를 잴 수 없음")
        r = olen / nlen
        worst = max(worst, r, 1 / r)
        cut_ = os.path.join(work, f"{tag}_c{k}.wav")
        ff("-ss", f"{nb[k]:.3f}", "-t", f"{nlen:.3f}", "-i", new_wav, "-ac", "1", "-ar", "48000", "-c:a", "pcm_s16le", cut_)
        st = os.path.join(work, f"{tag}_s{k}.wav")
        lf_stretch(cut_, st, r)
        exact = os.path.join(work, f"{tag}_x{k}.wav")   # 샘플 단위로 정확히 원래 길이
        ns = int(round(olen * 48000))
        ff("-i", st, "-af", f"apad=whole_len={ns},atrim=end_sample={ns}", "-ac", "1", "-ar", "48000", "-c:a", "pcm_s16le", exact)
        segs.append(exact)
    lst = os.path.join(work, f"{tag}_list.txt")
    with open(lst, "w", encoding="utf-8") as f:
        f.write("".join(f"file '{os.path.abspath(s_).replace(chr(92), '/')}'\n" for s_ in segs))
    out = os.path.join(work, f"{tag}_fit.wav")
    ff("-f", "concat", "-safe", "0", "-i", lst, "-c:a", "pcm_s16le", out)
    return out, worst


@task("line_fix")
def t_line_fix(t):
    p = t.get("payload") or {}
    old, new = (p.get("old") or "").strip(), (p.get("new") or "").strip()
    if not old or not new:
        raise RuntimeError("무엇을 무엇으로 고칠지(예: '계심' → '계집')가 없습니다")
    ed = rpc("agent_get_edit", p_token=TOKEN, p_project=p["project_id"]) or {}
    tl = (ed.get("project") or {}).get("timeline") or {}
    takes = ed.get("takes") or {}
    c = next((x for x in tl.get("clips") or [] if x.get("id") == p.get("clip_id")), None)
    if not c or c.get("take_id") not in takes:
        raise RuntimeError("타임라인에서 그 컷을 찾지 못했습니다")
    tk = takes[c["take_id"]]
    code = tk.get("code") or "컷"
    ep = (ed.get("episode") or {}).get("id") or t.get("episode_id")
    ctx = rpc("agent_context", p_token=TOKEN, p_episode=ep) or {}
    stt_model = setting(ctx, "generation", "stt_model", "scribe_v1")
    work = os.path.join(HOME, "work", f"linefix_{t['id'][:8]}")
    os.makedirs(work, exist_ok=True)
    vid = None
    stt_secs, tts_chars = 0.0, 0
    try:
        progress(f"{code}: 대사와 효과음 나누는 중")
        src = take_source(c["take_id"], tk)
        sp = split_voice_sfx(src, work, code)
        if not sp:
            raise RuntimeError(f"{code}에 소리가 없습니다")
        voice, sfx = sp
        fps = media_info(src).get("fps") or 24
        progress(f"{code}: 대사 받아쓰는 중 — '{old}' 찾기")
        v16 = os.path.join(work, "voice16.wav")
        ff("-i", voice, "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", v16)
        _, words = stt_words(v16, stt_model)
        stt_secs += media_secs(v16)
        found = lf_sentence(words, old, p.get("near") or "")
        if not found:
            heard = " ".join(w["w"] for w in words)[:200]
            raise RuntimeError(f"{code} 소리에서 '{old}'를 찾지 못했습니다. 받아쓴 말: {heard}")
        a, b, hit = found
        ow = words[a:b + 1]
        before = " ".join(w["w"] for w in ow)
        # 고친 문장: 그 문장에서 old(또는 받아쓰기가 비슷하게 들은 말) 자리만 new로 — 나머지 글자·띄어쓰기는 그대로
        after = re.sub(r"\s+", " ", lf_replace(before, old, new)).strip()
        if lf_norm(after) == lf_norm(before):
            log(f"대사 고치기 {code}: 받아쓰기는 이미 '{new}'로 들음 — 대표가 들은 대로 다시 또렷하게 읽힘")
        S, E = ow[0]["s"], ow[-1]["e"]
        log(f"대사 고치기 {code}: '{before}' → '{after}' ({S:.2f}~{E:.2f}초)")
        # 원래 문장의 높이·크기
        seg16 = os.path.join(work, "orig_seg16.wav")
        ff("-ss", f"{S:.3f}", "-t", f"{E - S:.3f}", "-i", v16, "-c:a", "pcm_s16le", seg16)
        osm = lf_wav_mono16(seg16)
        of0, orms = lf_f0(osm), lf_rms(osm)
        # 목소리 복제: 이 컷 대사 소리(최대 90초)
        progress(f"{code}: 이 컷 목소리 본뜨는 중")
        sample = os.path.join(work, "sample.mp3")
        ff("-i", voice, "-t", "90", "-ac", "1", "-ar", "44100", "-b:a", "192k", sample)
        vid = el_clone(sample, f"nyx_tmp_{code}_{uuid.uuid4().hex[:4]}")
        cands, fails = [], []
        for n in range(LF_TRIES):
            tag = f"t{n}"
            try:
                progress(f"{code}: 고친 문장 읽히는 중 ({n + 1}/{LF_TRIES}) — '{after}'")
                mp3 = os.path.join(work, f"{tag}.mp3")
                with open(mp3, "wb") as f:
                    f.write(lf_tts(vid, after, 1000 + n * 37))
                tts_chars += len(after)
                nwav16 = os.path.join(work, f"{tag}_16.wav")
                ff("-i", mp3, "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", nwav16)
                _, nw = stt_words(nwav16, stt_model)
                stt_secs += media_secs(nwav16)
                if len(nw) != len(ow):
                    raise RuntimeError(f"단어 수가 다름(원래 {len(ow)} · 새 {len(nw)}: {' '.join(w['w'] for w in nw)})")
                if lf_norm(new) not in lf_norm(" ".join(w["w"] for w in nw)):
                    raise RuntimeError(f"새 소리에서 '{new}'가 들리지 않음: {' '.join(w['w'] for w in nw)}")
                ok_, why = lf_same(" ".join(w["w"] for w in nw), after)
                if not ok_:
                    raise RuntimeError(f"읽은 문장이 고친 문장과 다름({why}): {' '.join(w['w'] for w in nw)}")
                nwav48 = os.path.join(work, f"{tag}_48.wav")
                ff("-i", mp3, "-ac", "1", "-ar", "48000", "-c:a", "pcm_s16le", nwav48)
                progress(f"{code}: 단어마다 원래 입 모양 시각에 맞추는 중 ({n + 1}/{LF_TRIES})")
                fit, worst = lf_fit(nwav48, nw, ow, work, tag)
                if worst > 1.8:
                    raise RuntimeError(f"말 빠르기 차이가 너무 큼(최대 {worst:.1f}배)")
                # 높이·크기 맞추기
                f16 = os.path.join(work, f"{tag}_fit16.wav")
                ff("-i", fit, "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", f16)
                fsm = lf_wav_mono16(f16)
                nf0, nrms = lf_f0(fsm), lf_rms(fsm)
                semi = 12 * math.log2(of0 / nf0) if of0 and nf0 else 0.0
                semi = semi - 12 * round(semi / 12)   # 높이 재기의 옥타브(12반음) 실수는 접는다 — 같은 목소리 복제라 실제 옥타브 차이는 없다
                if abs(semi) > 6:
                    raise RuntimeError(f"목소리 높이가 너무 다름({semi:+.1f}반음)")
                gain = (orms / nrms) if orms and nrms else 1.0
                gain = max(0.25, min(4.0, gain))
                adj = os.path.join(work, f"{tag}_adj.wav")
                af = f"volume={gain:.3f}"
                if abs(semi) > 0.5:
                    k_ = 2 ** (semi / 12)
                    af = f"asetrate={int(48000 * k_)},aresample=48000,atempo={1 / k_:.5f}," + af
                ff("-i", fit, "-af", af + f",apad=whole_len={int(round((E - S) * 48000))},atrim=end_sample={int(round((E - S) * 48000))}",
                   "-ac", "2", "-ar", "48000", "-c:a", "pcm_s16le", adj)
                # 바꿔 끼우기: 문장 구간만(앞뒤 25ms 이음) · 그 구간의 배경은 효과음·현장음 줄로 채움
                F, A, B = 0.025, S - 0.025, E + 0.025
                full = os.path.join(work, f"{tag}_full.wav")
                ff("-i", src, "-i", sfx, "-i", adj, "-filter_complex",
                   f"[0:a]aresample=48000,aformat=channel_layouts=stereo,volume='1-clip(min((t-{A:.3f})/{F},({B:.3f}-t)/{F}),0,1)':eval=frame[o];"
                   f"[1:a]volume='clip(min((t-{A:.3f})/{F},({B:.3f}-t)/{F}),0,1)':eval=frame[s];"
                   f"[2:a]adelay={int(round(S * 1000))}|{int(round(S * 1000))}[n];"
                   f"[o][s][n]amix=inputs=3:normalize=0:duration=first[m]",
                   "-map", "[m]", "-ac", "2", "-ar", "48000", "-c:a", "pcm_s16le", full)
                # 검사: 그 구간을 다시 받아써서 고친 말이 들리는지 · 단어 시작이 1프레임 안인지
                chk = os.path.join(work, f"{tag}_chk.wav")
                ff("-i", full, "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", chk)
                _, cw = stt_words(chk, stt_model)
                stt_secs += media_secs(chk)
                cw = [w for w in cw if w["e"] > S - 0.15 and w["s"] < E + 0.15]
                heard = " ".join(w["w"] for w in cw)
                if lf_norm(new) not in lf_norm(heard):
                    raise RuntimeError(f"바꾼 소리에서 '{new}'가 들리지 않음: {heard}")
                if lf_norm(old) != lf_norm(new) and lf_norm(old) in lf_norm(heard) and lf_norm(old) not in lf_norm(new):
                    raise RuntimeError(f"바꾼 소리에 아직 '{old}'가 들림: {heard}")
                if len(cw) != len(ow):
                    raise RuntimeError(f"검사 받아쓰기 단어 수가 다름: {heard}")
                ok_, why = lf_same(heard, after)
                if not ok_:   # 글자가 더 붙거나 빠졌으면(예: 계집집) 탈락
                    raise RuntimeError(f"들리는 문장이 고친 문장과 다름({why}): {heard}")
                diff = max(abs(x["s"] - y["s"]) for x, y in zip(cw, ow))
                frame = 1.0 / fps
                if diff > frame + 0.005:
                    raise RuntimeError(f"단어 시작이 {diff * 1000:.0f}ms 어긋남(1프레임 {frame * 1000:.0f}ms 넘음)")
                cands.append({"wav": full, "diff_ms": round(diff * 1000), "semi": round(semi, 1), "gain": round(gain, 2), "stretch": round(worst, 2), "heard": heard})
                log(f"대사 고치기 {code} 후보 {n + 1} 통과: 어긋남 {diff * 1000:.0f}ms · 높이 {semi:+.1f}반음 · 크기 x{gain:.2f}")
            except Exception as ex:
                fails.append(f"{n + 1}번: {str(ex)[:160]}")
                log(f"대사 고치기 {code} 후보 {n + 1} 탈락: {ex}")
        if not cands:
            raise RuntimeError(f"{code}: 기준을 넘는 소리를 세 번 다 만들지 못해 넣지 않았습니다(원래 그대로). " + " / ".join(fails[:3]))
        # 통과한 후보 → 새 테이크(영상은 원본 그대로 복사, 소리만 바꿈)
        progress(f"{code}: 후보 {len(cands)}개 올리는 중")
        cut_id = tk.get("cut_id") or (rpc("agent_get_take", p_token=TOKEN, p_id=c["take_id"]) or {}).get("cut_id")
        if not cut_id:
            raise RuntimeError(f"{code}: 원래 테이크의 컷을 찾지 못했습니다")
        keep_dir = os.path.join(HOME, "takes_linefix")
        os.makedirs(keep_dir, exist_ok=True)
        sid = (ed.get("episode") or {}).get("series_id") or "series"
        out_c = []
        for j, cd in enumerate(cands, 1):
            mp4 = os.path.join(keep_dir, f"{c['take_id'][:8]}_{uuid.uuid4().hex[:6]}.mp4")
            ff("-i", src, "-i", cd["wav"], "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-c:a", "aac", "-b:a", "256k", "-ar", "48000", "-ac", "2",
               "-movflags", "+faststart", mp4)
            new_id = rpc("agent_save_take", p_token=TOKEN, p={"cut_id": cut_id, "model": "line_fix", "resolution": tk.get("resolution"),
                                                             "seconds": int(round(float(tk.get("seconds") or media_secs(mp4)))), "status": "completed", "usd": 0})
            base = f"{sid}/E{int((ed.get('episode') or {}).get('number') or 0):02d}/linefix/{new_id}"
            pub = {}
            if os.path.getsize(mp4) < 48 * 1024 * 1024:
                pub["preview"] = storage_upload(base + ".mp4", mp4, "video/mp4")
            pf = (tk.get("files") or {}).get("poster")
            if pf:
                pub["poster"] = pf
            rpc("agent_save_take", p_token=TOKEN, p={"id": new_id, "verdict": tk.get("verdict") or "pass", "score": tk.get("score"),
                                                    "files": {**pub, PLATFORM: {"original": mp4}, "line_fix": {"from_take": c["take_id"], "old": old, "new": new,
                                                                                                                "before": before, "after": after, "candidate": j, **{k: cd[k] for k in ("diff_ms", "semi", "gain", "stretch")}}}})
            out_c.append({"take_id": new_id, **{k: cd[k] for k in ("diff_ms", "semi", "gain", "stretch", "heard")}})
        # 편집 타임라인에 후보 목록 저장(그 사이 대표가 고친 것을 덮지 않게 방금 것을 다시 읽어서)
        ed2 = rpc("agent_get_edit", p_token=TOKEN, p_project=p["project_id"]) or {}
        tl2 = (ed2.get("project") or {}).get("timeline") or tl
        fixes = [x for x in tl2.get("line_fixes") or [] if x.get("id") != p.get("fix_id")]
        fixes.append({"id": p.get("fix_id") or ("lf" + uuid.uuid4().hex[:6]), "clip_id": c["id"], "cut_id": cut_id, "code": code,
                      "old": old, "new": new, "before": before, "after": after, "start": S, "end": E, "from_take": c["take_id"],
                      "cands": out_c, "status": "ready", "at": datetime.now().isoformat(timespec="seconds"),
                      "fails": fails})
        tl2["line_fixes"] = fixes[-20:]
        rpc("agent_save_edit", p_token=TOKEN, p_project=p["project_id"], p_timeline=tl2)
        notify(f"{code} 대사 고치기 후보 {len(out_c)}개", f"'{before}' → '{after}' · 편집 탭에서 들어 보고 고르세요", "info")
        return (f"{code} '{before}' → '{after}' · 통과한 후보 {len(out_c)}개(단어 어긋남 " + ", ".join(f"{x['diff_ms']}ms" for x in out_c)
                + f") · 편집 탭에서 골라 주세요" + (f" · 탈락 {len(fails)}개" if fails else ""))
    except Exception as ex:
        try:   # 편집 탭에 실패 이유를 남긴다(원래 소리는 그대로)
            ed2 = rpc("agent_get_edit", p_token=TOKEN, p_project=p["project_id"]) or {}
            tl2 = (ed2.get("project") or {}).get("timeline") or {}
            for x in tl2.get("line_fixes") or []:
                if x.get("id") == p.get("fix_id"):
                    x.update({"status": "failed", "error": str(ex)[:400]})
            rpc("agent_save_edit", p_token=TOKEN, p_project=p["project_id"], p_timeline=tl2)
        except Exception as ex2:
            log(f"대사 고치기 실패 기록 실패: {ex2}")
        raise
    finally:
        if vid:
            el_voice_delete(vid)
        if stt_secs:
            log_cost("audio", "elevenlabs", "speech-to-text", {"seconds": round(stt_secs, 1)}, episode_id=ep, outcome="success", note=f"대사 고치기 받아쓰기 {code}")
        if tts_chars:
            log_cost("audio", "elevenlabs", "eleven_multilingual_v2", {"characters": tts_chars}, episode_id=ep, outcome="success", note=f"대사 고치기 문장 읽기 {code}")
        shutil.rmtree(work, ignore_errors=True)


@task("intro_plan")
def t_intro_plan(t):
    p = t.get("payload") or {}
    ed = rpc("agent_get_edit", p_token=TOKEN, p_project=p["project_id"]) or {}
    proj = ed.get("project") or {}
    tl = proj.get("timeline") or {}
    takes = ed.get("takes") or {}
    clips, total, _ = tl_layout({**tl, "clips": [c for c in tl.get("clips") or [] if c.get("take_id") in takes]})
    if not clips:
        raise RuntimeError("타임라인에 컷이 없습니다 — 영상을 먼저 타임라인에 넣어 주세요")
    info = [{"clip_id": c["id"], "dur": c["dur"], **{k: (takes.get(c["take_id"]) or {}).get(k) for k in ("code", "scene_no", "dialogue", "summary")}} for c in clips]
    progress("감독이 대본을 읽고 소개자막(인물 첫 등장·시점) 자리를 잡는 중")
    items = intro_plan_items((ed.get("episode") or {}).get("id") or t.get("episode_id"), info, p.get("hint"))
    keep = [i for i in tl.get("intros") or [] if i.get("manual")]   # 대표가 직접 넣은 소개자막은 남긴다
    tl["intros"] = keep + items
    rpc("agent_save_edit", p_token=TOKEN, p_project=p["project_id"], p_timeline=tl)
    pn = [i for i in items if i["kind"] == "person"]
    tn = [i for i in items if i["kind"] == "time"]
    return f"소개자막 {len(items)}개 — 인물 {len(pn)}(" + ", ".join(f"{i.get('title') + ' ' if i.get('title') else ''}{i['name']}" for i in pn)[:200] + f") · 시점 {len(tn)}" + (f"(" + ", ".join(i["text"] for i in tn)[:120] + ")" if tn else "")


def video_size(src):
    r = subprocess.run([ffmpeg(), "-hide_banner", "-i", src], capture_output=True, text=True, timeout=60)
    m = re.search(r"Video:.*?(\d{2,5})x(\d{2,5})", r.stderr or "")
    return (int(m.group(1)), int(m.group(2))) if m else (720, 1280)


def take_source(take_id, tk):
    """이 컴퓨터에 있는 원본을 쓰고, 없으면 미리보기(저장소)나 원래 주소에서 받아 둔다."""
    f = tk.get("files") or {}
    for key in (PLATFORM, "mac", "windows"):
        p = (f.get(key) or {}).get("original")
        if p and os.path.exists(p):
            return p
    cache = os.path.join(HOME, "work", "src", f"{take_id}.mp4")
    if os.path.exists(cache):
        return cache
    if f.get("preview"):
        return fetch_to(storage_signed_url("takes", f["preview"], 900), cache)
    if tk.get("remote_url"):
        return fetch_to(tk["remote_url"], cache)
    raise RuntimeError(f"{tk.get('code')} 영상 파일을 찾지 못했습니다")


def episode_dir(ed):
    settings = ed.get("settings") or {}
    e = ed.get("episode") or {}
    d = os.path.join(local_root(settings.get("storage")), safe(ed.get("series_title") or "시리즈"),
                     f"EP{int(e.get('number') or 0):02d}_{safe(e.get('title'), 30)}", "00_편집본")
    os.makedirs(d, exist_ok=True)
    return d


def even(n):
    n = int(n)
    return n - (n % 2)


def premiere_xml(path, name, clips, srcs, musics, W, H, total, src_dir, vos=None):
    """프리미어 프로·다빈치에서 여는 타임라인(FCP7 XML). 영상 V1, 대사 A1·A2, 음악 A3·A4, 내레이션 A5·A6. 소스는 같은 폴더의 '소스'에 복사."""
    import urllib.parse
    from xml.sax.saxutils import escape as x
    fps = 30
    fr = lambda s: int(round(float(s) * fps))
    def url(p):
        p = os.path.abspath(p).replace("\\", "/")
        if not p.startswith("/"):
            p = "/" + p
        return "file://localhost" + urllib.parse.quote(p, safe="/:")
    os.makedirs(src_dir, exist_ok=True)
    files, fdefs = {}, {}
    def file_el(fid, p, dur_f, video=True):
        if fid in fdefs:
            return f'<file id="{fid}"/>'
        fdefs[fid] = True
        vid = f"<video><samplecharacteristics><width>{W}</width><height>{H}</height></samplecharacteristics></video>" if video else ""
        return (f'<file id="{fid}"><name>{x(os.path.basename(p))}</name><pathurl>{url(p)}</pathurl>'
                f"<rate><timebase>{fps}</timebase><ntsc>FALSE</ntsc></rate><duration>{dur_f}</duration>"
                f"<media>{vid}<audio><samplecharacteristics><depth>16</depth><samplerate>48000</samplerate></samplecharacteristics>"
                f"<channelcount>2</channelcount></audio></media></file>")
    vitems, a1, a2 = [], [], []
    for i, (c, src) in enumerate(zip(clips, srcs), 1):
        key = os.path.abspath(src)
        if key not in files:
            dst = os.path.join(src_dir, f"{c.get('code') or 'clip'}_{len(files) + 1}.mp4".replace("/", "_"))
            if not os.path.exists(dst):
                shutil.copyfile(src, dst)
            files[key] = (f"file-{len(files) + 1}", dst, fr(c.get("src_len") or c["out"]))
        fid, dst, durf = files[key]
        st, en = fr(c["start"]), fr(c["start"] + c["dur"])
        cin, cout = fr(c["in"]), fr(c["out"])
        nm = x(c.get("code") or f"clip{i}")
        vitems.append(f'<clipitem id="v{i}"><name>{nm}</name><duration>{durf}</duration><rate><timebase>{fps}</timebase><ntsc>FALSE</ntsc></rate>'
                      f"<start>{st}</start><end>{en}</end><in>{cin}</in><out>{cout}</out>{file_el(fid, dst, durf)}</clipitem>")
        off = fr(float(c.get("voice_offset") or 0))
        ast, aen = max(0, st + off), max(0, st + off) + (en - st)
        g = float(c.get("voice_gain") if c.get("voice_gain") is not None else 1)
        lvl = (f'<filter><effect><name>Audio Levels</name><effectid>audiolevels</effectid><effecttype>audiolevels</effecttype><mediatype>audio</mediatype>'
               f'<parameter><parameterid>level</parameterid><name>Level</name><value>{g:.3f}</value></parameter></effect></filter>') if abs(g - 1) > 0.01 else ""
        for trk, lst in ((1, a1), (2, a2)):
            lst.append(f'<clipitem id="a{trk}_{i}"><name>{nm} 대사</name><duration>{durf}</duration><rate><timebase>{fps}</timebase><ntsc>FALSE</ntsc></rate>'
                       f"<start>{ast}</start><end>{aen}</end><in>{cin}</in><out>{cout}</out><file id=\"{fid}\"/>"
                       f"<sourcetrack><mediatype>audio</mediatype><trackindex>{trk}</trackindex></sourcetrack>{lvl}</clipitem>")
    m1, m2 = [], []
    for j, (m, local) in enumerate(musics, 1):
        dst = os.path.join(src_dir, f"music_{j}{os.path.splitext(local)[1] or '.mp3'}")
        if not os.path.exists(dst):
            shutil.copyfile(local, dst)
        srclen = fr(m.get("src_len") or m.get("out") or 60)
        mi, mo = fr(m.get("in") or 0), fr(m.get("out") or (m.get("src_len") or 60))
        st = fr(m.get("start") or 0)
        g = float(m.get("gain") if m.get("gain") is not None else 0.6)
        fid = f"music-{j}"
        for trk, lst in ((1, m1), (2, m2)):
            lst.append(f'<clipitem id="m{trk}_{j}"><name>{x(m.get("name") or "음악")}</name><duration>{srclen}</duration><rate><timebase>{fps}</timebase><ntsc>FALSE</ntsc></rate>'
                       f"<start>{st}</start><end>{st + (mo - mi)}</end><in>{mi}</in><out>{mo}</out>{file_el(fid, dst, srclen, video=False)}"
                       f"<sourcetrack><mediatype>audio</mediatype><trackindex>{trk}</trackindex></sourcetrack>"
                       f'<filter><effect><name>Audio Levels</name><effectid>audiolevels</effectid><effecttype>audiolevels</effecttype><mediatype>audio</mediatype>'
                       f'<parameter><parameterid>level</parameterid><name>Level</name><value>{g:.3f}</value></parameter></effect></filter></clipitem>')
    n1, n2 = [], []
    for j, (v, local) in enumerate(vos or [], 1):
        dst = os.path.join(src_dir, f"narration_{j}{os.path.splitext(local)[1] or '.mp3'}")
        if not os.path.exists(dst):
            shutil.copyfile(local, dst)
        ln = fr(media_secs(dst) or v.get("len") or 3)
        st = fr(v.get("start") or 0)
        g = float(v.get("gain") if v.get("gain") is not None else 1)
        fid = f"vo-{j}"
        for trk_i, lst in ((1, n1), (2, n2)):
            lst.append(f'<clipitem id="n{trk_i}_{j}"><name>내레이션 {j}</name><duration>{ln}</duration><rate><timebase>{fps}</timebase><ntsc>FALSE</ntsc></rate>'
                       f"<start>{st}</start><end>{st + ln}</end><in>0</in><out>{ln}</out>{file_el(fid, dst, ln, video=False)}"
                       f"<sourcetrack><mediatype>audio</mediatype><trackindex>{trk_i}</trackindex></sourcetrack>"
                       f'<filter><effect><name>Audio Levels</name><effectid>audiolevels</effectid><effecttype>audiolevels</effecttype><mediatype>audio</mediatype>'
                       f'<parameter><parameterid>level</parameterid><name>Level</name><value>{g:.3f}</value></parameter></effect></filter></clipitem>')
    trk = lambda items: "<track>" + "".join(items) + "</track>"
    xml = (f'<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE xmeml>\n<xmeml version="4"><sequence id="seq1"><name>{x(name)}</name>'
           f"<duration>{fr(total)}</duration><rate><timebase>{fps}</timebase><ntsc>FALSE</ntsc></rate>"
           f"<media><video><format><samplecharacteristics><width>{W}</width><height>{H}</height><pixelaspectratio>square</pixelaspectratio>"
           f"<rate><timebase>{fps}</timebase><ntsc>FALSE</ntsc></rate></samplecharacteristics></format>{trk(vitems)}</video>"
           f"<audio>{trk(a1)}{trk(a2)}{trk(m1) if m1 else ''}{trk(m2) if m2 else ''}{trk(n1) if n1 else ''}{trk(n2) if n2 else ''}</audio></media></sequence></xmeml>")
    with open(path, "w", encoding="utf-8") as f:
        f.write(xml)


SLOW_WORDS = [(r"\bvery slowly\b", "at natural real-time speed"), (r"\bslowly\b", "at natural speed"), (r"\bvery slow\b", "natural"),
              (r"\bslow\b(?=\s+(?:step|push|push-in|dolly|move|movement|turn|nod|tilt|pan|lift|rise|motion))", "natural"),
              (r"\bgradually\b", "smoothly"), (r"\b(?:over|across) the (?:full|whole|entire) shot\b", "within about one second"),
              (r"\blanguid(?:ly)?\b", "natural")]


def realtime_prompt(p, ctx, cut):
    """대표 지시(12/1): 따로 지시하지 않은 느린 동작을 없앤다. 대본·지시에 슬로 모션/천천히가 있으면 그대로 둔다."""
    asked = " ".join(str(x or "") for x in [cut.get("dialogue"), (cut.get("staging") or {}).get("owner_note"), cut.get("fix_request")])
    if re.search(r"슬로\s*모션|slow[ -]?motion|천천히|느리게", asked, re.I):
        return p
    q = p
    for pat, rep in SLOW_WORDS:
        q = re.sub(pat, rep, q, flags=re.I)
    if "real-time speed" not in q:
        q = q.rstrip() + "\nSPEED: Everything moves at natural real-time speed — no slow motion; each action finishes within about one second, then hold the reaction."
    return q


def retime_src(src, speed, work):
    """영상을 speed배로(1.25 = 빠르게). 소리는 음 높이 그대로 빠르게(atempo). 같은 파일·배속은 한 번만 만든다."""
    try:
        sp = float(speed or 1)
    except (TypeError, ValueError):
        sp = 1.0
    if abs(sp - 1) < 0.01:
        return src
    sp = max(0.5, min(3.0, sp))
    out = os.path.join(work, f"rt_{hashlib.sha1((src + str(sp)).encode()).hexdigest()[:10]}.mp4")
    if os.path.exists(out):
        return out
    at, r = [], sp
    while r > 2.0:
        at.append("atempo=2.0"); r /= 2.0
    while r < 0.5:
        at.append("atempo=0.5"); r /= 0.5
    at.append(f"atempo={r:.4f}")
    if has_audio(src):
        ff("-i", src, "-filter_complex", f"[0:v]setpts=PTS/{sp:.4f}[v];[0:a]{','.join(at)}[a]", "-map", "[v]", "-map", "[a]",
           "-c:v", "libx264", "-preset", "veryfast", "-crf", "16", "-c:a", "aac", "-b:a", "192k", out)
    else:
        ff("-i", src, "-vf", f"setpts=PTS/{sp:.4f}", "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "16", out)
    return out


@task("assemble")
def t_assemble(t):
    rid = (t.get("payload") or {}).get("render_id")
    r = rpc("agent_get_render", p_token=TOKEN, p_id=rid)
    if not r:
        raise RuntimeError("조립 요청을 찾지 못했습니다")
    upd = lambda **p: rpc("agent_update_render", p_token=TOKEN, p_id=rid, p=p)
    ed = rpc("agent_get_edit", p_token=TOKEN, p_project=r["project_id"]) or {}
    tl, kind = r["timeline"], r["kind"]
    takes = ed.get("takes") or {}
    upd(status="running", progress="재료 모으는 중")
    try:
        # 쓸 수 없는 컷을 먼저 빼고 위치를 계산한다(나중에 빼면 그 뒤 소리·자막이 빠진 길이만큼 어긋났음)
        tl = {**tl, "clips": [c for c in tl.get("clips") or [] if c.get("take_id") in takes]}
        clips, total, subs = tl_layout(tl)
        if not clips:
            raise RuntimeError("타임라인에 쓸 수 있는 컷이 없습니다")
        work = os.path.join(HOME, "work", f"render_{rid}")
        os.makedirs(work, exist_ok=True)
        covers, vos = tl_extras(tl, clips, total)   # 쇼트 방식: 덮는 쇼트(위층 화면)·내레이션
        covers = [o for o in covers if o.get("take_id") in takes]
        progress(f"재료 {len(clips) + len(covers)}개를 동시에 받는 중")
        allsrc = parallel([(lambda c=c: take_source(c["take_id"], takes[c["take_id"]])) for c in clips + covers], workers=4)
        bad = next((x for x in allsrc if isinstance(x, Exception)), None)
        if bad:
            raise bad
        srcs, csrcs = allsrc[:len(clips)], allsrc[len(clips):]
        # 배속(편집의 '속도'): 원본을 그 배속으로 바꾼 파일을 쓴다 — 타임라인의 in/out은 바뀐 파일 기준 초
        srcs = [retime_src(src, c.get("speed"), work) for c, src in zip(clips, srcs)]
        csrcs = [retime_src(src, o.get("speed"), work) for o, src in zip(covers, csrcs)]
        W, H = video_size(srcs[0])
        vfps = int(round(media_info(srcs[0]).get("fps") or 24))   # 12/22 대표 규칙: 결과물 fps = 영상 원본 fps(지금 24). 예전엔 30으로 고정
        if kind == "preview":
            s = 640 / max(W, H)
            W, H = even(W * s), even(H * s)
        W, H = even(W), even(H)
        musics = []
        for m in tl.get("music") or []:
            if not m.get("path"):
                continue
            local = os.path.join(HOME, "work", "music", os.path.basename(m["path"]))
            if not os.path.exists(local):
                fetch_to(storage_signed_url("takes", m["path"], 900), local)
            musics.append((m, local))
        args, fc, alab = [], [], []
        for i, (c, src) in enumerate(zip(clips, srcs)):
            args += ["-i", src]
            a, b, gap = float(c["in"]), float(c["out"]), float(c.get("gap") or 0)
            pad = f",tpad=start_duration={gap:.3f}:start_mode=add:color=black" if gap > 0 else ""
            # 실제 파일이 설계 길이보다 짧아도 마지막 장면을 늘려 정확히 (b-a)초로 맞춘다(아니면 컷마다 소리와 영상이 조금씩 어긋남)
            fc.append(f"[{i}:v]trim=start={a:.3f}:end={b:.3f},setpts=PTS-STARTPTS,fps={vfps},tpad=stop_mode=clone:stop_duration=2,trim=duration={max(0.04, b - a):.3f},"
                      f"scale={W}:{H}:force_original_aspect_ratio=decrease,pad={W}:{H}:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p{pad}[v{i}]")
            if has_audio(src):
                at = max(0.0, c["start"] + float(c.get("voice_offset") or 0))
                g = max(0.0, min(3.0, float(c.get("voice_gain") if c.get("voice_gain") is not None else 1)))
                ms = int(at * 1000)
                fc.append(f"[{i}:a]atrim=start={a:.3f}:end={b:.3f},asetpts=PTS-STARTPTS,aresample=48000,aformat=channel_layouts=stereo,"
                          f"volume={g:.2f},adelay={ms}|{ms},apad=whole_dur={total:.3f}[a{i}]")
                alab.append(f"[a{i}]")
        n, nc = len(clips), len(covers)
        fc.append("".join(f"[v{i}]" for i in range(n)) + f"concat=n={n}:v=1:a=0" + ("[vbase]" if nc else "[vcat]"))
        # 덮는 쇼트: 주 화면 소리는 그대로 두고 화면만 그 구간 동안 위에 얹는다(소리는 쓰지 않음)
        prev = "vbase"
        for j, (o, src) in enumerate(zip(covers, csrcs)):
            args += ["-i", src]
            i0 = max(0.0, float(o.get("in") or 0))
            st, du = float(o["start"]), float(o["dur"])
            fc.append(f"[{n + j}:v]trim=start={i0:.3f}:end={i0 + du:.3f},setpts=PTS-STARTPTS,fps={vfps},tpad=stop_mode=clone:stop_duration=1,trim=duration={du:.3f},"
                      f"scale={W}:{H}:force_original_aspect_ratio=decrease,pad={W}:{H}:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p,setpts=PTS+{st:.3f}/TB[cv{j}]")
            out = "vcat" if j == nc - 1 else f"ov{j}"
            fc.append(f"[{prev}][cv{j}]overlay=eof_action=pass:enable='between(t,{st:.3f},{st + du:.3f})'[{out}]")
            prev = out
        # 내레이션: 따로 만든 목소리를 대사·현장음 줄에 섞는다
        vo_args, volab, vo_locals = [], [], []
        for j, v in enumerate(vos):
            local = os.path.join(HOME, "work", "vo", os.path.basename(v["path"]))
            if not os.path.exists(local):
                fetch_to(storage_signed_url("takes", v["path"], 900), local)
            vo_args += ["-i", local]
            k = n + nc + len(musics) + j
            g = max(0.0, min(3.0, float(v.get("gain") if v.get("gain") is not None else 1)))
            ms = int(float(v["start"]) * 1000)
            fc.append(f"[{k}:a]asetpts=PTS-STARTPTS,aresample=48000,aformat=channel_layouts=stereo,volume={g:.2f},adelay={ms}|{ms},apad=whole_dur={total:.3f}[vo{j}]")
            volab.append(f"[vo{j}]")
            vo_locals.append((v, local))
        sub_ok = bool(subs) and bool((tl.get("settings") or {}).get("burn_subs"))
        intros_all = tl_intros(tl, clips, total)
        intros = intros_all if (tl.get("settings") or {}).get("burn_intros") is not False else []
        vsrc = "vcat"
        if kind == "final":   # 12/16 편집용 내보내기: 자막·소개자막을 새기지 않은 깨끗한 영상도 따로
            fc.append("[vcat]split=2[vclean][vcatx]")
            vsrc = "vcatx"
        if intros:   # 소개자막(12/15): 대사 자막과 따로, 위치·크기가 다른 글자로 늘 화면에 새긴다
            write_intros_ass(intros, os.path.join(work, "intros.ass"), W, H)
            fc.append(f"[{vsrc}]subtitles=intros.ass[vint]")
            vsrc = "vint"
        if sub_ok:
            write_subs(subs, os.path.join(work, "subs.srt"), os.path.join(work, "subs.vtt"))
            fc.append(f"[{vsrc}]subtitles=subs.srt:force_style='FontSize={14 if kind == 'preview' else 18},Outline=2,MarginV=40'[vout]")
        else:
            fc.append(f"[{vsrc}]null[vout]")
        def mixdown(labels, name):
            if not labels:
                fc.append(f"anullsrc=r=48000:cl=stereo,atrim=end={total:.3f}[{name}]")
            else:
                fc.append("".join(labels) + f"amix=inputs={len(labels)}:normalize=0:dropout_transition=0,apad=whole_dur={total:.3f},atrim=end={total:.3f}[{name}]")
        if kind == "final":   # 대사·현장음과 내레이션을 따로 받을 수 있게 나눠 둔다(합친 소리는 완성본에)
            mixdown(alab, "cl")
            if volab:
                mixdown(volab, "vo")
                fc += ["[cl]asplit=2[cl1][clx]", "[vo]asplit=2[vo1][vox]", f"[cl1][vo1]amix=inputs=2:normalize=0,atrim=end={total:.3f}[dlg]"]
            else:
                fc.append("[cl]asplit=2[dlg][clx]")
        else:
            mixdown(alab + volab, "dlg")
        mlab = []
        for j, (m, local) in enumerate(musics):
            k = n + nc + j
            args += ["-i", local]
            mi, mo = float(m.get("in") or 0), float(m.get("out") or 0)
            dur = max(0.5, mo - mi) if mo > mi else None
            trim = f"atrim=start={mi:.3f}" + (f":end={mo:.3f}" if dur else "")
            fi, fo = float(m.get("fade_in") or 0), float(m.get("fade_out") or 0)
            # 끝 페이드는 '실제로 들리는 끝'에서: 음악이 영상 끝을 넘으면 넘는 부분은 잘리므로 영상 끝에 맞춰 줄어들게(12/1 대표 지적)
            heard = max(0.5, total - max(0.0, float(m.get("start") or 0)))
            hd = min(dur, heard) if dur else heard
            fo = min(fo, hd)
            fades = (f",afade=t=in:d={fi:.2f}" if fi > 0 else "") + (f",afade=t=out:st={max(0, hd - fo):.2f}:d={fo:.2f}" if fo > 0 else "")
            g = max(0.0, min(3.0, float(m.get("gain") if m.get("gain") is not None else 0.6)))
            ms = int(max(0.0, float(m.get("start") or 0)) * 1000)
            fc.append(f"[{k}:a]{trim},asetpts=PTS-STARTPTS,aresample=48000,aformat=channel_layouts=stereo{fades},volume={g:.2f},adelay={ms}|{ms},apad=whole_dur={total:.3f}[m{j}]")
            mlab.append(f"[m{j}]")
        mixdown(mlab, "mus")
        args += vo_args
        fc.append("[dlg]anull[dlg1]" if kind == "final" else "[dlg]asplit=2[dlg1][dlg2]")
        fc.append("[mus]asplit=2[mus1][mus2]")
        fc.append("[dlg1][mus1]amix=inputs=2:normalize=0,atrim=end=%.3f[mix]" % total)
        e = ed.get("episode") or {}
        tag = f"EP{int(e.get('number') or 0):02d}"
        out_mp4 = os.path.join(work, f"{tag}.mp4")
        cmd = [ffmpeg(), "-hide_banner", "-loglevel", "error", "-y", *args, "-filter_complex", ";".join(fc),
               "-map", "[vout]", "-map", "[mix]", "-c:v", "libx264", "-preset", "veryfast", "-crf", "28" if kind == "preview" else "17",
               "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k" if kind == "preview" else "256k", "-movflags", "+faststart", out_mp4]
        if kind == "final":
            cmd += ["-map", "[vclean]", "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "17", "-pix_fmt", "yuv420p", os.path.join(work, f"{tag}_video_clean.mp4"),
                    "-map", "[clx]", "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", os.path.join(work, f"{tag}_dialogue_sfx.wav"),
                    "-map", "[mus2]", "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", os.path.join(work, f"{tag}_music.wav")]
            if volab:
                cmd += ["-map", "[vox]", "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", os.path.join(work, f"{tag}_narration.wav")]
        else:
            cmd += ["-map", "[dlg2]", "-c:a", "aac", "-b:a", "96k", os.path.join(work, "stem_voice.m4a"),
                    "-map", "[mus2]", "-c:a", "aac", "-b:a", "96k", os.path.join(work, "stem_music.m4a")]
        upd(progress=f"{'미리보기' if kind == 'preview' else '완성본'} 조립 중 ({len(clips)}컷 · {total:.1f}초)")
        progress(f"ffmpeg 조립 {len(clips)}컷 {total:.1f}초")
        rr = subprocess.run(cmd, capture_output=True, text=True, timeout=3600, cwd=work)
        if rr.returncode != 0 and (sub_ok or intros):
            log(f"자막 굽기 실패, 자막 없이 다시: {(rr.stderr or '')[-200:]}")
            cmd[cmd.index("-filter_complex") + 1] = ";".join(re.sub(r"^(\[\w+\])subtitles=.*?(\[\w+\])$", r"\1null\2", x) for x in fc)
            rr = subprocess.run(cmd, capture_output=True, text=True, timeout=3600, cwd=work)
            if rr.returncode == 0:
                notify("자막을 새기지 못했습니다", "글꼴 문제로 대사·소개자막 없이 만들었습니다. 에이전트 기록을 확인해 주세요")
        if rr.returncode != 0:
            raise RuntimeError(f"조립 실패: {(rr.stderr or '')[-400:]}")
        files = {"seconds": total, "clips": len(clips), "audio_clips": len(alab), "covers": nc, "narration": len(vos)}   # 소리가 있는 컷 수(0이면 결과물에 대사 소리 없음)
        srt, vtt = os.path.join(work, f"{tag}_ko.srt"), os.path.join(work, f"{tag}_ko.vtt")
        if subs:
            write_subs(subs, srt, vtt)
        sid = e.get("series_id") or "series"
        base = f"{sid}/E{int(e.get('number') or 0):02d}/edit/{kind}_{rid[:8]}_{uuid.uuid4().hex[:4]}"   # 다시 시도해도 '이미 있음'으로 실패하지 않게
        if kind == "preview":
            files["preview"] = storage_upload(base + ".mp4", out_mp4, "video/mp4")
            files["voice"] = storage_upload(base + "_voice.m4a", os.path.join(work, "stem_voice.m4a"), "audio/mp4")
            files["music"] = storage_upload(base + "_music.m4a", os.path.join(work, "stem_music.m4a"), "audio/mp4")
        else:
            d = os.path.join(episode_dir(ed), f"v{r.get('rev') or 1}_{datetime.now():%m%d_%H%M}")
            os.makedirs(d, exist_ok=True)
            final = os.path.join(d, f"{tag}_final.mp4")   # 12/22 대표 규칙: 내려받는 묶음의 이름은 모두 영문·숫자·-·_
            shutil.move(out_mp4, final)
            for nm in (f"{tag}_video_clean.mp4", f"{tag}_dialogue_sfx.wav", f"{tag}_music.wav", f"{tag}_narration.wav"):
                if os.path.exists(os.path.join(work, nm)):
                    shutil.move(os.path.join(work, nm), os.path.join(d, nm))
            if subs:
                shutil.copyfile(srt, os.path.join(d, f"{tag}_subtitles_ko.srt"))
            if intros_all:   # 소개자막: 위치·크기까지 담은 .ass(다빈치·VLC)와 글자만 담은 .srt(프리미어·캡컷)
                write_intros_ass(intros_all, os.path.join(d, f"{tag}_intro_titles.ass"), W, H)
                with open(os.path.join(d, f"{tag}_intro_titles.srt"), "w", encoding="utf-8") as f:
                    for k, x in enumerate(intros_all, 1):
                        txt = x["text"] if x["kind"] == "time" else (f"{x['title']}\n{x['name']}" if x.get("title") else x["name"])
                        f.write(f"{k}\n{ts(x['start'])} --> {ts(x['end'])}\n{txt}\n\n")
            for c in clips:
                c["code"] = c.get("code") or (takes.get(c["take_id"]) or {}).get("code")
            iso = {}
            if (tl.get("settings") or {}).get("split_sfx", True):   # 대사·효과음 나누기(ElevenLabs Voice Isolator, 분당 약 $0.12)
                upd(progress="편집용: 컷 소리를 대사·효과음으로 나누는 중")
                for c, src in zip(clips, srcs):
                    k = os.path.abspath(src)
                    if k in iso:
                        continue
                    try:
                        iso[k] = split_voice_sfx(src, work, c.get("code") or "")
                    except Exception as ex:
                        log(f"대사·효과음 나누기 실패({c.get('code')}) — 이 컷은 원래 소리 그대로: {ex}")
                        iso[k] = None
                        if "401" in str(ex) or "quota" in str(ex).lower() or "키" in str(ex):
                            break
            try:
                xml_path = os.path.join(d, f"{tag}_premiere.xml")
                info = edit_xml(xml_path, f"{tag} {e.get('title') or ''}".strip(),
                                clips, srcs, musics, vo_locals, even(W), even(H), total, d, {k: v for k, v in iso.items() if v})
                upd(progress="편집용: XML과 소스 파일 맞는지 확인 중")
                probs = verify_edit_xml(xml_path, d)
                info["check"] = "통과" if not probs else probs[:20]
                files["xml"] = not probs
                files["xml_info"] = info
                if probs:
                    log("편집 XML 확인 실패: " + " / ".join(probs[:10]))
                    files["xml_error"] = "XML과 소스가 맞지 않음: " + " / ".join(probs[:5])
                    notify(f"{tag} 편집 XML 확인 실패", "\n".join(probs[:8]))
            except Exception as ex:
                log(f"편집 XML 실패(완성본은 정상): {ex}")
                files["xml_error"] = str(ex)[:300]
            with open(os.path.join(d, "timeline.json"), "w", encoding="utf-8") as f:
                json.dump({"episode": e, "rev": r.get("rev"), "seconds": total, "timeline": tl}, f, ensure_ascii=False, indent=2)
            files["folder"] = d
            files["platform"] = PLATFORM
            try:
                if files.get("xml_error"):
                    raise RuntimeError("XML·소스 확인을 통과하지 못해 편집용 묶음을 만들지 않았습니다 — " + files["xml_error"])
                upd(progress="편집용 묶음(zip) 만드는 중")
                files["dl"] = export_package(d, tag, e, clips, srcs, total, base, final, upd)
            except Exception as ex:
                log(f"편집용 묶음 실패(완성본 폴더는 정상): {ex}")
                files["dl_error"] = str(ex)[:300]
            small = os.path.join(work, "small.mp4")
            s = 640 / max(W, H)
            ff("-i", final, "-vf", f"scale={even(W * s)}:{even(H * s)}", "-c:v", "libx264", "-preset", "veryfast", "-crf", "28",
               "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", small)
            files["preview"] = storage_upload(base + ".mp4", small, "video/mp4")
            for key, nm in (("voice", f"{tag}_dialogue_sfx.wav"), ("music", f"{tag}_music.wav")):
                m4a = os.path.join(work, f"stem_{key}.m4a")
                ff("-i", os.path.join(d, nm), "-c:a", "aac", "-b:a", "96k", m4a)
                files[key] = storage_upload(f"{base}_{key}.m4a", m4a, "audio/mp4")
        if subs:
            files["vtt"] = storage_upload(base + ".vtt", vtt, "text/vtt")
        upd(status="done", progress="완료", files=files)
        if kind == "final":
            notify(f"{tag} 완성본 저장", f"{files['folder']}\n완성 영상·영상만·대사·배경음악·자막이 함께 있습니다")
        shutil.rmtree(work, ignore_errors=True)
        return f"{kind} {len(clips)}컷 {total:.1f}초" + (f" → {files.get('folder')}" if files.get("folder") else "")
    except Exception as ex:
        upd(status="failed", error=str(ex)[:1500])
        raise


EXPORT_README = """{tag} 편집용 묶음 — NYX WHITE DIRECTOR
만든 때: {when} · 길이 {secs:.1f}초 · 컷 {n}개

※ 묶음 안의 폴더·파일 이름은 모두 영문·숫자·-·_ 만, 소리 파일은 모두 WAV 48kHz 스테레오, 영상은 원본과 같은 {fps}fps입니다.

[완성본]
  {tag}_final.mp4 ............ 타임라인 그대로 완성된 영상(소리·자막 포함)

[전체 줄(모두 영상과 같은 길이 · 0초부터 맞춰 깔면 됩니다)]
  {tag}_video_clean.mp4 ...... 자막·소개자막을 새기지 않은 깨끗한 영상(무음)
  {tag}_dialogue_sfx.wav ..... 컷에 들어 있던 소리(대사+효과음)
  {tag}_narration.wav ........ 내레이션(있을 때만)
  {tag}_music.wav ............ 배경음악(크기·페이드 적용된 그대로)
  {tag}_subtitles_ko.srt ..... 대사 자막(있을 때)
  {tag}_intro_titles.srt / .ass ... 인물 소개·시점 자막(.ass는 위치·크기 포함)

[source — 종류별·씬별로 나눈 원본 · 이름은 영문·숫자·-·_ 만 · 소리는 모두 WAV 48kHz 스테레오]
  source/video/S01 … ........ 컷 영상(소리 없음, 자르기 전 원본 · 예: E01-S01-G01.mp4)
  source/dialogue/S01 … ..... 컷마다 대사만 뽑은 소리(예: E01-S01-G01_dialogue.wav)
  source/sfx/S01 … .......... 컷마다 효과음·현장음(예: E01-S01-G01_sfx.wav · 대사가 나오는 동안은 크게 줄임)
  source/music/ ............. 배경음악(music_01.wav …)
  source/narration/ ......... 내레이션(narration_01.wav …)
  ※ 대사·효과음 나누기가 안 된 컷은 dialogue 폴더에 '_dialogue_with_sfx.wav'로 들어 있습니다.
  cuts/ ...................... 타임라인 순서대로 자른 그대로의 컷(소리 포함) — 이름: 순서_컷코드_시작위치(밀리초)ms.mp4

[편집 프로젝트 — 타임라인 그대로 열기]
  {tag}_premiere.xml (시퀀스 {fps}fps = 영상 원본과 같음 · 압축 전에 XML과 소스 파일을 모두 대조해 확인함)
    Premiere Pro: 파일 > 가져오기 / DaVinci Resolve: 파일 > 가져오기 > 타임라인
    · 빈(폴더): 영상 · 대사 · 효과음·현장음(각각 씬별) · 음악 · 내레이션 · 시퀀스
    · 시퀀스: '{tag} 전체' + 씬마다 하나(S01, S02 …)
    · 줄: V1 영상 · A1·A2 대사 · A3·A4 효과음·현장음 · A5·A6 배경음악 · A7·A8 내레이션 (크기·위치 그대로)
    '미디어 오프라인'이 뜨면 압축을 푼 폴더의 'source' 폴더를 지정해 다시 연결하세요(이름으로 한 번에 연결됨).
  캡컷·브루 등 XML을 못 여는 프로그램: '{tag}_video_clean.mp4' + 소리 파일들을 0초에 맞춰 깔고 자막 .srt를 불러오면 같은 결과입니다.

  timeline.json ............... 타임라인 원본 데이터(보관용)
"""


def export_package(d, tag, e, clips, srcs, total, base, final, upd):
    """완성본 폴더 → 대시보드에서 받을 수 있는 두 가지: 완성본 파일, 전체 편집용 zip(트랙별 파일·컷별·XML·자막)."""
    import zipfile
    cut_dir = os.path.join(d, "cuts")
    os.makedirs(cut_dir, exist_ok=True)
    for i, (c, src) in enumerate(zip(clips, srcs), 1):
        st = c["start"]
        nm = f"{i:02d}_{xml_safe(c.get('code') or 'clip')}_{int(round(st * 1000)):06d}ms.mp4"
        out = os.path.join(cut_dir, nm)
        if not os.path.exists(out):
            a, b = float(c["in"]), float(c["out"])
            ff("-ss", f"{a:.3f}", "-i", src, "-t", f"{max(0.04, b - a):.3f}", "-c:v", "libx264", "-preset", "veryfast", "-crf", "17",
               "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "256k", out)
    burn = ""
    with open(os.path.join(d, "README.txt"), "w", encoding="utf-8") as f:
        f.write(EXPORT_README.format(tag=tag, when=f"{datetime.now():%Y-%m-%d %H:%M}", secs=total, n=len(clips), burn=burn,
                                     fps=next((media_info(s_).get("fps") for s_ in srcs[:1]), 24) or 24))
    zpath = os.path.join(HOME, "work", f"{tag}_edit_package_{uuid.uuid4().hex[:6]}.zip")   # OneDrive 폴더가 아닌 작업 폴더에(동기화 부담 없게)
    root = f"{tag}_edit_package"
    probs = verify_package(d)   # 12/22 대표 규칙 5: 압축 전에 묶음 전체 확인
    if probs:
        notify(f"{tag} 편집용 묶음 확인 실패", "\n".join(probs[:8]))
        raise RuntimeError("압축 전 확인 실패: " + " / ".join(probs[:6]))
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_STORED, allowZip64=True) as z:
        for dirpath, _, fnames in os.walk(d):
            for fn in sorted(fnames):
                full = os.path.join(dirpath, fn)
                rel = os.path.relpath(full, d).replace("\\", "/")
                z.write(full, f"{root}/{rel}", compress_type=zipfile.ZIP_DEFLATED if fn.endswith((".txt", ".json", ".xml", ".srt", ".ass")) else zipfile.ZIP_STORED)
    upd(progress=f"받기용으로 올리는 중(완성본 {os.path.getsize(final) / 1048576:.0f}MB · 전체 {os.path.getsize(zpath) / 1048576:.0f}MB)")
    out = {"final": storage_upload_parts(base + "_final.mp4", final, "video/mp4"),
           "zip": storage_upload_parts(base + "_all.zip", zpath, "application/zip")}
    out["final"]["name"] = f"{tag}_final.mp4"
    out["zip"]["name"] = f"{tag}_edit_package.zip"
    xml_p = os.path.join(d, f"{tag}_premiere.xml")   # 12/24 대표 요청: XML만 따로 받기
    if os.path.exists(xml_p):
        out["xml"] = storage_upload_parts(base + "_premiere.xml", xml_p, "application/xml")
        out["xml"]["name"] = f"{tag}_premiere.xml"
    try:
        os.remove(zpath)
    except OSError:
        pass
    return out


EDIT_OPS = """사용할 수 있는 명령(ops):
- {"op":"remove","clip":"c3"}  클립 빼기
- {"op":"move","clip":"c3","to":0}  순서 바꾸기(to = 0부터 시작하는 새 위치)
- {"op":"cut_head","clip":"c3","sec":0.5}  앞부분 잘라내기 / {"op":"cut_tail","clip":"c3","sec":1}  뒷부분 잘라내기
- {"op":"extend_tail","clip":"c3","sec":0.5}  잘라 낸 뒷부분 되살리기(원본 길이 안에서) / {"op":"extend_head",...}
- {"op":"gap","clip":"c3","sec":2}  이 클립 앞 검은 화면(정적) 길이를 sec로
- {"op":"voice_offset","clip":"c3","sec":-0.5}  대사를 화면보다 먼저(음수)/나중(양수)
- {"op":"voice_gain","clip":"c3","gain":1.2}  대사 크기(1 = 그대로)
- {"op":"music_gain","music":"m1","gain":0.4} / {"op":"music_fade","music":"m1","fade_in":2,"fade_out":3} / {"op":"music_start","music":"m1","sec":12.5}
- {"op":"sub_text","sub":"s4","text":"바꾼 자막"} / {"op":"sub_remove","sub":"s4"}
쇼트 방식(덮는 쇼트·내레이션이 있을 때):
- {"op":"cover_remove","cover":"o2"}  덮는 쇼트 빼기(그 구간은 주 화면이 그대로 보임)
- {"op":"cover_at","cover":"o2","sec":1.5}  덮기 시작 위치(주 화면 클립 시작에서 몇 초 뒤) / {"op":"cover_len","cover":"o2","sec":2.5}  덮는 길이
- {"op":"cover_add","cut":"E01-S02-C04","clip":"c3","at":2,"len":2}  만들어진 덮는 쇼트를 이 주 화면 위에 다시 얹기
- {"op":"vo_remove","vo":"v1"} / {"op":"vo_at","vo":"v1","sec":0.5}  내레이션 위치(그 클립 시작에서 몇 초 뒤) / {"op":"vo_gain","vo":"v1","gain":1.2}"""


def apply_ops(tl, ops):
    clips = tl.setdefault("clips", [])
    find = lambda cid: next((c for c in clips if c.get("id") == cid), None)
    done = []
    for o in ops or []:
        op, c = o.get("op"), find(o.get("clip"))
        sec = float(o.get("sec") or 0)
        try:
            if op == "remove" and c:
                clips.remove(c)
                tl["subs"] = [s for s in tl.get("subs") or [] if s.get("clip_id") != c["id"]]
            elif op == "move" and c:
                clips.remove(c)
                clips.insert(max(0, min(len(clips), int(o.get("to") or 0))), c)
            elif op == "cut_head" and c:
                c["in"] = round(min(float(c["out"]) - 0.3, float(c["in"]) + sec), 3)
            elif op == "cut_tail" and c:
                c["out"] = round(max(float(c["in"]) + 0.3, float(c["out"]) - sec), 3)
            elif op == "extend_head" and c:
                c["in"] = round(max(0.0, float(c["in"]) - sec), 3)
            elif op == "extend_tail" and c:
                c["out"] = round(min(float(c.get("src_len") or c["out"]), float(c["out"]) + sec), 3)
            elif op == "gap" and c:
                c["gap"] = round(max(0.0, min(10.0, sec)), 2)
            elif op == "voice_offset" and c:
                c["voice_offset"] = round(max(-3.0, min(3.0, sec)), 2)
            elif op == "voice_gain" and c:
                c["voice_gain"] = round(max(0.0, min(3.0, float(o.get("gain") or 1))), 2)
            elif op.startswith("music_"):
                m = next((x for x in tl.get("music") or [] if x.get("id") == o.get("music")), None)
                if not m:
                    continue
                if op == "music_gain":
                    m["gain"] = round(max(0.0, min(3.0, float(o.get("gain") or 0.6))), 2)
                elif op == "music_fade":
                    m["fade_in"], m["fade_out"] = float(o.get("fade_in") or m.get("fade_in") or 0), float(o.get("fade_out") or m.get("fade_out") or 0)
                elif op == "music_start":
                    m["start"] = round(max(0.0, sec), 2)
            elif op.startswith("cover_") and op != "cover_add":
                o2 = next((x for x in tl.get("covers") or [] if x.get("id") == o.get("cover")), None)
                if not o2:
                    continue
                if op == "cover_remove":
                    tl["covers"].remove(o2)
                elif op == "cover_at":
                    o2["at"] = round(max(0.0, sec), 2)
                elif op == "cover_len":
                    o2["len"] = round(max(0.5, min(float(o2.get("src_len") or 4) - float(o2.get("in") or 0), sec)), 2)
            elif op == "cover_add":
                src = next((x for x in tl.get("cover_pool") or [] if x.get("code") == o.get("cut")), None)
                if not src or not find(o.get("clip")):
                    continue
                tl.setdefault("covers", []).append({**{k: v for k, v in src.items() if k != "code"}, "id": f"o{uuid.uuid4().hex[:6]}", "clip_id": o["clip"],
                                                    "at": round(max(0.0, float(o.get("at") or 1)), 2), "len": round(max(0.5, float(o.get("len") or 2)), 2)})
            elif op.startswith("vo_"):
                v = next((x for x in tl.get("vo") or [] if x.get("id") == o.get("vo")), None)
                if not v:
                    continue
                if op == "vo_remove":
                    tl["vo"].remove(v)
                elif op == "vo_at":
                    v["at"] = round(max(0.0, sec), 2)
                elif op == "vo_gain":
                    v["gain"] = round(max(0.0, min(3.0, float(o.get("gain") or 1))), 2)
            elif op in ("sub_text", "sub_remove"):
                s = next((x for x in tl.get("subs") or [] if x.get("id") == o.get("sub")), None)
                if not s:
                    continue
                if op == "sub_text":
                    s["text"] = str(o.get("text") or s["text"])
                else:
                    tl["subs"].remove(s)
            else:
                continue
            done.append(o)
        except Exception as ex:
            log(f"편집 명령 건너뜀 {o}: {ex}")
    return done


@task("song_analyze")
def t_song_analyze(t):
    """올린 노래: 길이 + 가사 줄별 시각(받아쓰기 단어 시각, 대표 가사가 있으면 그 줄에 맞춤)."""
    p = t.get("payload") or {}
    sid = p["song_id"]
    rpc("agent_song_set", p_token=TOKEN, p_id=sid, p={"status": "analyzing", "error": None})
    work = os.path.join(HOME, "work", f"song_{sid[:8]}")
    os.makedirs(work, exist_ok=True)
    try:
        src = os.path.join(work, "song")
        fetch_to(storage_signed_url("takes", p.get("vocal_path") or p["path"], 1800), src)
        wav = os.path.join(work, "song.wav")
        ff("-i", src, "-vn", "-ac", "1", "-ar", "16000", wav)
        secs = media_secs(wav)
        if p.get("vocal_path"):
            full = os.path.join(work, "full")
            fetch_to(storage_signed_url("takes", p["path"], 1800), full)
            secs = media_secs(full) or secs
        progress("노래 가사 시각 받아 적는 중")
        words = stt_song_words(wav)
        lines = song_lines(words, p.get("lyrics") or "")
        rpc("agent_song_set", p_token=TOKEN, p_id=sid, p={"status": "ready", "seconds": round(secs, 2), "lines": lines, "error": None})
        _SONGS.pop(t.get("episode_id"), None)
        return f"노래 {secs:.0f}초 · 가사 {len(lines)}줄"
    except Exception as ex:
        rpc("agent_song_set", p_token=TOKEN, p_id=sid, p={"status": "failed", "error": str(ex)[:300]})
        raise
    finally:
        shutil.rmtree(work, ignore_errors=True)


def stt_song_words(path):
    """노래 가사 받아쓰기(언어 자동) → 단어 [{s,e,text}]. (같은 이름 stt_words가 둘이라 영상 감수 받아쓰기·자막 맞추기를 덮어쓰고 있었음 12/22)"""
    boundary = "----nyx" + uuid.uuid4().hex
    with open(path, "rb") as f:
        data = f.read()
    part = lambda k, v: f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
    body = part("model_id", "scribe_v1") + part("timestamps_granularity", "word") + part("tag_audio_events", "false") + \
        (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="a.wav"\r\nContent-Type: audio/wav\r\n\r\n').encode() + data + f"\r\n--{boundary}--\r\n".encode()
    req = urllib.request.Request("https://api.elevenlabs.io/v1/speech-to-text", data=body, method="POST",
                                 headers={"xi-api-key": el_key(), "Content-Type": f"multipart/form-data; boundary={boundary}"})
    try:
        with urllib.request.urlopen(req, timeout=600) as r:
            d = json.loads(r.read())
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"가사 받아쓰기 실패 {e.code}: {e.read()[:160]!r}") from None
    return [{"s": float(w.get("start") or 0), "e": float(w.get("end") or 0), "text": (w.get("text") or "").strip()}
            for w in d.get("words") or [] if w.get("type", "word") == "word" and (w.get("text") or "").strip()]


def song_lines(words, lyrics):
    """단어 시각 → 가사 줄. 대표가 가사를 붙여 넣었으면 그 줄 순서대로 글자 수에 맞춰 단어를 나눠 담는다."""
    if not words:
        return []
    given = [re.sub(r"\s+", " ", ln).strip() for ln in (lyrics or "").splitlines()]
    given = [ln for ln in given if ln and not re.fullmatch(r"\[.*\]|\(.*\)", ln)]   # [Verse]·(코러스) 같은 표시는 뺀다
    if given:
        total = sum(len(ln.replace(" ", "")) for ln in given) or 1
        wl = sum(len(w["text"]) for w in words) or 1
        out, i = [], 0
        for k, ln in enumerate(given):
            need = len(ln.replace(" ", "")) / total * wl
            got, start = 0, i
            while i < len(words) and (got < need * 0.9 or i == start) and (len(given) - k - 1) <= len(words) - i - 1:
                got += len(words[i]["text"]); i += 1
            if k == len(given) - 1:
                i = len(words)
            seg = words[start:i] or words[min(start, len(words) - 1):min(start, len(words) - 1) + 1]
            out.append({"s": round(seg[0]["s"], 2), "e": round(seg[-1]["e"], 2), "text": ln})
        return out
    out, cur = [], []
    for w in words:   # 가사가 없으면: 0.6초 넘게 쉬거나 한 줄이 길어지면 줄을 나눈다
        if cur and (w["s"] - cur[-1]["e"] > 0.6 or w["e"] - cur[0]["s"] > 7):
            out.append(cur); cur = []
        cur.append(w)
    if cur:
        out.append(cur)
    return [{"s": round(c[0]["s"], 2), "e": round(c[-1]["e"], 2), "text": " ".join(x["text"] for x in c)} for c in out]


NARR_TAG_SYS = """너는 한국 드라마 녹음 감독이다. 대표가 한글로 적은 내레이션 감정·말투를 ElevenLabs v3 오디오 태그로 바꾼다.
- 영어 소문자 태그 1~4개, 대괄호로: 예 [soft] [wistful] [slow]  /  [urgent] [loud] [businesslike]  /  [whispers] [tired]
- 감정·속도·크기·숨결만. 나이·성별·억양·인물 묘사는 넣지 않는다(목소리가 바뀌므로).
- 답은 <tags>[..] [..]</tags> 한 줄만."""


@task("narration")
def t_narration(t):
    """내레이션 보관함: 대사·감정·누구 목소리 → ElevenLabs로 만들어 보관함에 길이와 함께 넣는다(편집에서 끌어 놓음)."""
    p = t.get("payload") or {}
    nid, ep = p["nid"], t["episode_id"]
    speaker, text, emotion = (p.get("speaker") or "").strip(), (p.get("text") or "").strip(), (p.get("emotion") or "").strip()
    rpc("agent_narration_set", p_token=TOKEN, p_id=nid, p={"status": "making", "error": None})
    try:
        if not text:
            raise RuntimeError("대사가 비어 있습니다")
        ctx = rpc("agent_context", p_token=TOKEN, p_episode=ep)
        gen = (ctx.get("settings") or {}).get("generation") or {}
        path, secs = narration_make(ep, nid, speaker, text, emotion)
        return f"{speaker} 내레이션 {secs}초"

    except Exception as ex:
        rpc("agent_narration_set", p_token=TOKEN, p_id=nid, p={"status": "failed", "error": str(ex)[:300]})
        raise


@task("edit_command")
def t_edit_command(t):
    p = t.get("payload") or {}
    ed = rpc("agent_get_edit", p_token=TOKEN, p_project=p["project_id"])
    tl = (ed.get("project") or {}).get("timeline") or {}
    takes = ed.get("takes") or {}
    clips, total, _ = tl_layout(tl)
    table = [{"clip": c["id"], "code": c.get("code") or (takes.get(c.get("take_id")) or {}).get("code"), "position_sec": c["start"],
              "summary": ((takes.get(c.get("take_id")) or {}).get("summary") or "")[:100],
              "length": c["dur"], "in": c["in"], "out": c["out"], "src_len": c.get("src_len"), "gap_before": c.get("gap") or 0,
              "voice_offset": c.get("voice_offset") or 0, "voice_gain": c.get("voice_gain", 1),
              "dialogue": ((takes.get(c.get("take_id")) or {}).get("dialogue") or "")[:120]} for c in clips]
    music = [{k: m.get(k) for k in ("id", "name", "start", "in", "out", "gain", "fade_in", "fade_out")} for m in tl.get("music") or []]
    subs = [{k: s.get(k) for k in ("id", "clip_id", "text")} for s in (tl.get("subs") or [])][:200]
    cov, vos = tl_extras(tl, clips, total)
    cov = [{"cover": o["id"], "code": (takes.get(o.get("take_id")) or {}).get("code"), "on_clip": o["clip_id"], "at": o.get("at"), "len": o["dur"],
            "position_sec": o["start"], "summary": ((takes.get(o.get("take_id")) or {}).get("summary") or "")[:80]} for o in cov]
    vos = [{"vo": v["id"], "on_clip": v["clip_id"], "at": v.get("at"), "position_sec": v["start"], "text": (v.get("text") or "")[:80], "gain": v.get("gain", 1)} for v in vos]
    system = f"""너는 드라마 편집 보조다. 대표의 말을 타임라인 명령으로 바꾼다. 컷 이름(S03 C02, E01-S03-C02, 세 번째 컷 등)은 code와 position으로 찾는다.
애매하면 가장 그럴듯한 해석 하나만 하고 summary에 그렇게 해석했다고 적는다.
편집(자르기·순서·소리·자막·음악)으로 되는 것은 ops로 한다.
영상 자체를 바꿔야 하는 요청(누가 나오는지, 인물 모습, 구도·카메라 무빙·포커스, 연기·동작, 배경 등)은 remake로 보낸다 —
감독이 그 컷 프롬프트를 고쳐 다시 만들고, 새 영상이 나오면 편집실 타임라인의 그 컷이 자동으로 바뀐다(대표가 이미 이렇게 하라고 정함).
remake의 instruction은 감독이 바로 프롬프트에 옮길 수 있게 구체적으로(대표가 한 말 그대로 + 앞뒤 컷과의 연결). 한 컷에 여러 요청이면 하나로 합친다.
대사 발음·단어가 틀렸을 때(예: ‘계집’이라고 해야 하는데 ‘계심’이라고 함, 이름을 잘못 부름)는 remake가 아니라 linefix로 보낸다 —
영상은 그대로 두고 그 말이 든 문장 소리만 그 인물 목소리로 다시 녹음해 입 모양 시각에 맞춰 바꿔 끼운다(후보를 대표가 들어 보고 고름).
linefix의 old는 지금 들리는(틀린) 말, new는 맞는 말 — 대표가 말한 글자 그대로. near는 그 말이 든 문장(대표가 문장·앞뒤 말을 알려 줬거나 그 컷 대사에서 분명할 때만, 아니면 빈칸).
그 컷 자막에 old가 있으면 ops로 자막 글자도 new로 고친다.
색보정·화면 효과처럼 둘 다 안 되는 것만 summary로 설명한다.
{EDIT_OPS}
답 형식: <json>{{"ops": [...], "remake": [{{"clip": "클립 id", "instruction": "감독에게 갈 대표 지시"}}], "linefix": [{{"clip": "클립 id", "old": "틀린 말", "new": "맞는 말", "near": "그 문장(모르면 빈칸)"}}], "summary": "무엇을 바꿨고 무엇을 다시 만들게 했는지 한두 줄(한국어)"}}</json>
JSON 글자 안에서는 큰따옴표(")를 쓰지 않는다 — 대사나 인용은 ‘ ’ 또는 「 」로 쓴다."""
    user = f"[대표 지시]\n{p.get('text')}\n\n[클립 {len(table)}개, 전체 {total:.1f}초]\n{json.dumps(table, ensure_ascii=False)}\n\n[음악]\n{json.dumps(music, ensure_ascii=False)}\n\n[자막]\n{json.dumps(subs, ensure_ascii=False)}"
    if cov or vos or tl.get("cover_pool"):
        user += (f"\n\n[덮는 쇼트(위층 화면, 소리는 아래 주 화면 것)]\n{json.dumps(cov, ensure_ascii=False)}\n[내레이션]\n{json.dumps(vos, ensure_ascii=False)}"
                 + f"\n[다시 얹을 수 있는 덮는 쇼트(cover_add의 cut)]\n{json.dumps([x.get('code') for x in tl.get('cover_pool') or []], ensure_ascii=False)}")
    res = {}
    for attempt in range(2):   # 답의 JSON이 깨지면(글자 안 큰따옴표 등) 한 번 더
        text, _ = claude("claude-sonnet-5-5", system, user + ("" if not attempt else "\n\n[중요] 지난 답의 JSON이 깨졌다(글자 안의 큰따옴표 등). 글자 안에는 큰따옴표를 쓰지 말고, <json>{...}</json> 하나만."),
                         max_tokens=6000, stage="edit", episode_id=(ed.get("episode") or {}).get("id"), note="말로 편집" + (" (다시)" if attempt else ""))
        res = safe_json(text)
        if res:
            break
    if not res:
        raise RuntimeError("편집 보조의 답을 읽지 못했습니다(두 번 시도). 말을 조금 나눠서 다시 해 주세요")
    done = apply_ops(tl, res.get("ops"))
    # 영상을 다시 만들어야 하는 것: 감독(대표 지시 — 최우선) → 바로 생성 → 새 영상이 통과하면 편집실 타임라인에서 자동 교체
    sent = []
    by_clip = {c["id"]: c for c in clips}
    for r in (res.get("remake") or [])[:12]:
        c = by_clip.get(r.get("clip")) if isinstance(r, dict) else None
        tk = takes.get((c or {}).get("take_id")) or {}
        cid = tk.get("cut_id") or (c or {}).get("cut_id")
        ins = (r.get("instruction") or "").strip() if isinstance(r, dict) else ""
        if not cid or not ins:
            continue
        try:
            cur = rpc("agent_get_cut", p_token=TOKEN, p_id=cid) or {}
            rpc("agent_update_cut", p_token=TOKEN, p_id=cid, p={"fix_request": f"[대표 지시 — 최우선 · 편집실 말로 편집] {ins}\n(대표 원문: {p.get('text')})"[:3000], "status": "designed"})
            epid = cur.get("episode_id") or (ed.get("episode") or {}).get("id")
            rpc("agent_add_task", p_token=TOKEN, p={"kind": "director", "episode_id": epid, "scene_no": cur.get("scene_no"), "cut_id": cid,
                                                   "payload": {"cut_id": cid}})
            # 영상 생성(결제)은 대표가 편집실에서 '다시 만들기 승인'을 눌러야 시작된다(DB 규칙: 생성은 대표 승인으로만)
            pend = tl.setdefault("pending", {})
            pend[cid] = {"since": datetime.now().isoformat(timespec="seconds"), "old_take": c.get("take_id"), "instruction": ins[:300],
                         "code": cur.get("code"), "episode_id": epid, "scene_no": cur.get("scene_no"), "need_approve": True}
            sent.append(cur.get("code") or cid)
            progress(f"{cur.get('code')}: 감독에게 다시 만들기 요청 — {ins[:120]}")
        except Exception as ex:
            log(f"말로 편집 → 다시 만들기 요청 실패 {cid}: {ex}")
    fixes = []
    for r in (res.get("linefix") or [])[:6]:   # 12/22 대사 한 문장 다시 녹음
        c = by_clip.get(r.get("clip")) if isinstance(r, dict) else None
        o_, n_ = ((r.get("old") or "").strip(), (r.get("new") or "").strip()) if isinstance(r, dict) else ("", "")
        if not c or not o_ or not n_:
            continue
        fid = "lf" + uuid.uuid4().hex[:6]
        code = (takes.get(c.get("take_id")) or {}).get("code") or c["id"]
        tl.setdefault("line_fixes", []).append({"id": fid, "clip_id": c["id"], "code": code, "old": o_, "new": n_, "status": "making",
                                                "from_take": c.get("take_id"), "at": datetime.now().isoformat(timespec="seconds")})
        rpc("agent_add_task", p_token=TOKEN, p={"kind": "line_fix", "episode_id": (ed.get("episode") or {}).get("id"),
                                               "payload": {"project_id": p["project_id"], "clip_id": c["id"], "old": o_, "new": n_, "fix_id": fid,
                                                           "near": (r.get("near") or "").strip()[:200]}})
        fixes.append(f"{code} ‘{o_}’→‘{n_}’")
    if done or sent or fixes:
        rpc("agent_save_edit", p_token=TOKEN, p_project=p["project_id"], p_timeline=tl)
    if sent:
        notify(f"편집실: {len(sent)}컷 다시 만들기 준비", f"{', '.join(sent)} — 감독이 대표 지시를 반영해 프롬프트를 고치는 중입니다. 편집실에서 '다시 만들기 승인'을 누르면 영상을 만들고, 새 영상이 나오면 타임라인에서 자동으로 바뀝니다", "info")
    return (res.get("summary") or "") + f" (편집 명령 {len(done)}개 적용" + (f" · 다시 만들기 {len(sent)}컷: {', '.join(sent)}" if sent else "") \
        + (f" · 대사 다시 녹음 {len(fixes)}건: {', '.join(fixes)} — 후보가 나오면 편집 탭에서 들어 보고 고르세요(2~4분)" if fixes else "") + ")"


# ================= 영상 수정본 묶음(대표 요청 12/24 · 1화 수정 요청서): 지정한 구간·컷만 새로 만들어 따로 보낸다 =================
# 수정 하나 = 짧은 새 생성(지정 길이 + 앞뒤 1초) 또는 고친 대사 소리. 원래 컷·타임라인은 건드리지 않는다(대표가 프리미어에서 바꿔 끼움).
# 이름: {tag}_fixNN_v1.mp4 · _dialogue.wav · _sfx.wav(48kHz 스테레오) · 내레이션 {tag}_narr_NN.wav
def fx_state_save(pid, key, patch):
    ed = rpc("agent_get_edit", p_token=TOKEN, p_project=pid) or {}
    tl = (ed.get("project") or {}).get("timeline") or {}
    fp = tl.setdefault("fix_pack", {})
    if key is None:
        fp.update(patch)
    else:
        fp.setdefault("items", {}).setdefault(key, {}).update(patch)
    rpc("agent_save_edit", p_token=TOKEN, p_project=pid, p_timeline=tl)
    return fp


def fx_sentence_wav(src_take, texts, work, tag):
    """그 테이크의 대사 줄에서 문장들을 찾아 이어 붙인 소리(목소리 본뜨기·참고 소리용). → wav 경로(48k 모노), 길이"""
    tk = rpc("agent_get_take", p_token=TOKEN, p_id=src_take) or {}
    src = take_source(src_take, tk)
    sp = split_voice_sfx(src, work, tk.get("code") or "")
    if not sp:
        raise RuntimeError("목소리를 본뜰 컷에 소리가 없습니다")
    voice = sp[0]
    v16 = os.path.join(work, f"{tag}_v16.wav")
    ff("-i", voice, "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", v16)
    _, words = stt_words(v16)
    segs = []
    for tx in texts:
        hit = lf_sentence(words, tx, tx)
        if not hit:
            log(f"목소리 문장 못 찾음({tk.get('code')}): {tx}")
            continue
        a, b, _ = hit
        segs.append((max(0.0, words[a]["s"] - 0.05), words[b]["e"] + 0.12))
    if not segs:
        raise RuntimeError(f"{tk.get('code')}에서 목소리 문장을 하나도 찾지 못했습니다")
    parts = []
    for i, (s, e) in enumerate(segs):
        pp = os.path.join(work, f"{tag}_p{i}.wav")
        ff("-ss", f"{s:.3f}", "-t", f"{e - s:.3f}", "-i", voice, "-ac", "1", "-ar", "48000", "-c:a", "pcm_s16le", pp)
        parts.append(pp)
    lst = os.path.join(work, f"{tag}_list.txt")
    with open(lst, "w", encoding="utf-8") as f:
        for pp in parts:
            f.write(f"file '{pp}'\n")
    out = os.path.join(work, f"{tag}_voice.wav")
    ff("-f", "concat", "-safe", "0", "-i", lst, "-c:a", "pcm_s16le", out)
    return out, media_secs(out)


def fx_voice_url(ctx, work, name, spec, ep=None):
    """참고 소리(Audio n): 지정한 컷의 그 인물 문장(영상 속 목소리)을 잘라 올린 것. 없으면 바이블 승인 목소리."""
    if spec:
        wav, _ = fx_sentence_wav(spec["take"], spec["texts"], work, "va_" + uuid.uuid4().hex[:4])
        mp3 = os.path.join(work, f"va_{uuid.uuid4().hex[:4]}.mp3")
        ff("-i", wav, "-t", "8", "-ac", "1", "-ar", "44100", "-b:a", "128k", mp3)
        sid = ((ctx.get("series") or {}).get("id")) or "series"
        pth = storage_upload(f"{sid}/voice_ref/fx_{uuid.uuid4().hex[:10]}.mp3", mp3, "audio/mpeg")
        return storage_signed_url("takes", pth, 7200)
    return ms_voice_ref(ctx, ep or (ctx.get("episode") or {}).get("id"), name)


def fx_merge_g(st, ov):
    g = {k: st.get(k) for k in ("references", "cast", "ref_notes", "shots", "location", "screen_direction", "lighting", "ambience", "rules_extra", "hold_end")}
    g["cast"] = json.loads(json.dumps(g.get("cast") or {}))
    for k, v in (ov or {}).items():
        if k == "cast":
            for n, c in (v or {}).items():
                if c is None:
                    g["cast"].pop(n, None)
                else:
                    g["cast"][n] = {**(g["cast"].get(n) or {}), **c}
        else:
            g[k] = v
    return g


def fx_generate(t, ctx, pid, it, base_cut, fpstate, submit_only=False):
    """수정 하나를 새로 생성 → 받은 원본 mp4 경로. 이미 맡긴 요청이 있으면 이어서 기다린다(두 번 결제 없음)."""
    gen = (ctx.get("settings") or {}).get("generation") or {}
    vm = ms_model(gen)
    name = it["name"]
    rid = (fpstate.get("items") or {}).get(name, {}).get("request_id")
    take_id = (fpstate.get("items") or {}).get(name, {}).get("gen_take")
    if not rid:
        if not base_cut.get("id") or not base_cut.get("staging"):
            raise RuntimeError(f"{name}: 원래 컷(연출 정보)을 찾지 못해 만들지 않았습니다(결제 없음)")
        g = fx_merge_g(base_cut.get("staging") or {}, it.get("g"))
        work = os.path.join(HOME, "work", f"fx_{name}_{uuid.uuid4().hex[:4]}")
        os.makedirs(work, exist_ok=True)
        try:
            imgs, kept = [], []
            for n in g.get("references") or []:
                b = bible_entry(ctx, n) or {}
                pths = b.get("images") or ((bible_entry(ctx, b["same_as"]) or {}).get("images") if b.get("same_as") else []) or []
                if not pths:
                    continue
                kept.append(n)
                imgs.append(storage_signed_url("bible", pths[0], 7200))
            g["references"] = kept
            g["prop_locks"] = [n for n in kept if (bible_entry(ctx, n) or {}).get("category") == "prop"]
            names, auds = [], []
            for n in it.get("voices") or []:
                u = fx_voice_url(ctx, work, n, (it.get("voice_from") or {}).get(n), base_cut.get("episode_id"))
                if u:
                    names.append(n)
                    auds.append(u)
            prompt = ms_prompt(ctx, g, names)
            fr_lines = []
            for fr in it.get("frame_refs") or []:   # 다른 컷의 실제 화면을 참고 사진으로(같은 장소로 이어지게)
                ftk = rpc("agent_get_take", p_token=TOKEN, p_id=fr["take"]) or {}
                fsrc = take_source(fr["take"], ftk)
                jpg = os.path.join(work, f"fr_{uuid.uuid4().hex[:4]}.jpg")
                ff("-ss", f"{float(fr.get('at') or 0):.2f}", "-i", fsrc, "-frames:v", "1", "-q:v", "2", jpg)
                sid0 = ((ctx.get("series") or {}).get("id")) or "series"
                imgs.append(storage_signed_url("takes", storage_upload(f"{sid0}/chain/fx_{uuid.uuid4().hex[:10]}.jpg", jpg, "image/jpeg"), 7200))
                fr_lines.append(f"Image {len(imgs)} = {fr.get('label') or 'a frame of the same place'}")
            if fr_lines:
                ls = prompt.split("\n")
                k = max([i for i, x in enumerate(ls) if re.match(r"(Image|Audio) \d+ =", x)] or [0])
                prompt = "\n".join(ls[:k + 1] + fr_lines + ls[k + 1:])
            if it.get("extra"):
                prompt += "\n\nMUST: " + it["extra"].strip()
        finally:
            shutil.rmtree(work, ignore_errors=True)
        body = {"prompt": prompt, "duration": int(it["secs"]), "resolution": it.get("res") or base_cut.get("resolution") or gen.get("resolution", "720p"),
                "generate_audio": True, "aspect_ratio": gen.get("aspect_ratio", "9:16"), "image_urls": imgs[:9]}
        if auds:
            body["audio_urls"] = auds
        body = ms_adapt(vm, body)
        route = vm["routes"]["ref"] if body.get("image_urls") else vm["routes"]["t2v"]
        if route == vm["routes"].get("t2v"):
            body.pop("image_urls", None)
            body.pop("audio_urls", None)
        idem = f"nyx-fx-{pid[:8]}-{name}-{uuid.uuid4().hex[:10]}"
        progress(f"{name}: {vm['name']} {body['resolution']} {body['duration']}초 생성 요청 · 참고 사진 {len(body.get('image_urls') or [])}장 · 목소리 {len(body.get('audio_urls') or [])}개")
        code, data = http_json(f"https://api.higgsfield.ai/{vm['base']}/{route}",
                               {**hf_auth_headers(), "Content-Type": "application/json", "Accept": "application/json", "Idempotency-Key": idem},
                               "POST", body, timeout=120)
        if code in (429, 500, 502, 503, 504):
            raise Retry(90, f"Higgsfield가 붐벼요({code}) — 잠시 뒤 다시 요청합니다")
        if code not in (200, 201, 202) or not isinstance(data, dict) or not (data.get("request_id") or data.get("id")):
            raise RuntimeError(f"{name} 생성 요청 실패 {code}: {str(data)[:300]}")
        rid = data.get("request_id") or data.get("id")
        fx_state_save(pid, name, {"status": "generating", "request_id": rid, "since": datetime.now().isoformat(timespec="seconds")})   # 받자마자 저장(12/24: 뒤에서 실패해 두 번 결제된 일)
        pm = f"{vm['key']}-ref-{body['resolution']}"
        cost_id = log_cost("video", "higgsfield", pm, {"seconds": body["duration"]}, episode_id=base_cut.get("episode_id"), scene_no=base_cut.get("scene_no"),
                           cut_id=base_cut.get("code"), outcome="pending", job_id=t["id"], note=f"영상 수정본 {name}")
        take_id = rpc("agent_save_take", p_token=TOKEN, p={"cut_id": base_cut["id"], "model": "fix_pack", "resolution": body["resolution"], "seconds": body["duration"],
                                                            "request_id": rid, "status": "submitted", "cost_event_id": cost_id,
                                                            "usd": estimate_usd("higgsfield", pm, {"seconds": body["duration"]})})
        fx_state_save(pid, name, {"status": "generating", "request_id": rid, "gen_take": take_id, "cost_id": cost_id, "prompt": body["prompt"][:6000],
                                  "since": datetime.now().isoformat(timespec="seconds")})
    if submit_only:
        return None, take_id
    status_url = f"https://api.higgsfield.ai/requests/{rid}/status"
    deadline, last, st = time.time() + 40 * 60, None, {}
    while time.time() < deadline:
        try:
            _, st = http_json(status_url, {**hf_auth_headers(), "Accept": "application/json"}, timeout=60)
        except Exception as ex:
            log(f"{name} 상태 확인 실패(다시): {ex}")
            time.sleep(10)
            continue
        s = (st or {}).get("status") if isinstance(st, dict) else None
        if s != last:
            progress(f"{name} 생성 상태: {s}")
            last = s
        if s in ("completed", "failed", "nsfw", "canceled"):
            break
        time.sleep(10)
    s = (st or {}).get("status") if isinstance(st, dict) else None
    cid = (fpstate.get("items") or {}).get(name, {}).get("cost_id")
    if s != "completed":
        if take_id:
            rpc("agent_save_take", p_token=TOKEN, p={"id": take_id, "status": s if s in ("failed", "nsfw", "canceled") else "failed", "error": f"생성 {s}"})
        if cid:
            set_cost_outcome([cid], "failed", f"생성 {s or '시간 초과'}", "tool")
        fx_state_save(pid, name, {"request_id": None, "status": "failed", "error": f"생성 {s or '시간 초과'}"})
        raise RuntimeError(f"{name} 생성 {s or '시간 초과'}")
    url = find_video_url(st)
    if not url:
        raise RuntimeError(f"{name} 완료됐지만 영상 주소가 없습니다: {str(st)[:200]}")
    raw = os.path.join(HOME, "takes_fix", f"{name}_{rid[:8]}.mp4")
    os.makedirs(os.path.dirname(raw), exist_ok=True)
    if not os.path.exists(raw):
        fetch_to(url, raw)
    if take_id:
        rpc("agent_save_take", p_token=TOKEN, p={"id": take_id, "status": "completed", "remote_url": url, "files": {PLATFORM: {"original": raw}}})
    if cid:
        set_cost_outcome([cid], "success")
    return raw, take_id


def fx_finish(it, raw, ref_take_src, outdir, tag, sid, epno, a=None, b=None):
    """원본 → 납품 규격: 24fps · 원래 컷과 같은 크기 · 소리 48kHz 스테레오, 대사·효과음 WAV 따로. 구간(a~b)이 있으면 그만큼만."""
    info = media_info(ref_take_src)
    fps = info.get("fps") or 24
    wh = subprocess.run([ffmpeg(), "-hide_banner", "-i", ref_take_src], capture_output=True, timeout=60).stderr.decode("utf-8", "replace")
    m = re.search(r"Video:.*?(\d{3,4})x(\d{3,4})", wh)
    W, H = (int(m.group(1)), int(m.group(2))) if m else (720, 1280)
    nm = f"{tag}_{it['name']}_{it.get('ver') or 'v1'}"
    work = os.path.join(HOME, "work", f"fxf_{it['name']}_{uuid.uuid4().hex[:4]}")
    os.makedirs(work, exist_ok=True)
    try:
        seg = raw
        if a is not None:
            seg = os.path.join(work, "seg.mkv")   # 구간만: 영상은 거의 무손실, 소리는 PCM 그대로(다음 단계에서 한 번만 압축)
            ff("-ss", f"{a:.3f}", "-i", raw, "-t", f"{b - a:.3f}", "-c:v", "libx264", "-preset", "veryfast", "-crf", "12", "-pix_fmt", "yuv420p",
               "-c:a", "pcm_s16le", "-ar", "48000", "-ac", "2", seg)
        sp = split_voice_sfx(seg, work, nm)
        dlg, sfx = (sp if sp else (None, None))
        d_out, s_out = os.path.join(outdir, nm + "_dialogue.wav"), os.path.join(outdir, nm + "_sfx.wav")
        secs = media_secs(seg)
        for srcw, dst in ((dlg, d_out), (sfx, s_out)):
            if srcw:
                ff("-i", srcw, "-af", f"apad,atrim=end={secs:.3f}", "-ac", "2", "-ar", "48000", "-c:a", "pcm_s16le", dst)
            else:
                ff("-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-t", f"{secs:.3f}", "-c:a", "pcm_s16le", dst)
        mix = s_out if it.get("audio") == "sfx" else None
        mp4 = os.path.join(outdir, nm + ".mp4")
        vf = f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},fps={fps:g},format=yuv420p"
        if mix:
            ff("-i", seg, "-i", mix, "-map", "0:v", "-map", "1:a", "-vf", vf, "-c:v", "libx264", "-preset", "medium", "-crf", "16", "-r", f"{fps:g}",
               "-c:a", "aac", "-b:a", "320k", "-ar", "48000", "-ac", "2", "-shortest", "-movflags", "+faststart", mp4)
        else:
            ff("-i", seg, "-vf", vf, "-c:v", "libx264", "-preset", "medium", "-crf", "16", "-r", f"{fps:g}",
               "-c:a", "aac", "-b:a", "320k", "-ar", "48000", "-ac", "2", "-movflags", "+faststart", mp4)
        # 검수용: 미리보기·장면 6장 모음
        sheet = os.path.join(work, "sheet.jpg")
        n = 6
        ff("-i", mp4, "-vf", f"fps={n / max(0.5, secs):.4f},scale=240:-2,tile={n}x1", "-frames:v", "1", "-q:v", "3", sheet)
        base = f"{sid}/E{epno:02d}/fixpack/{nm}_{uuid.uuid4().hex[:6]}"
        pub = {"preview": storage_upload(base + ".mp4", mp4, "video/mp4"), "sheet": storage_upload(base + "_sheet.jpg", sheet, "image/jpeg"),
               "secs": round(media_secs(mp4), 2), "fps": media_info(mp4).get("fps"), "size": f"{W}x{H}", "file": nm + ".mp4"}
        return pub
    finally:
        shutil.rmtree(work, ignore_errors=True)


def fx_narration(ctx, nr, outdir, tag, sid, epno, ep):
    """영상 속 그 인물 목소리를 본떠 내레이션 한 줄 녹음 → {tag}_narr_NN.wav(48k 스테레오). 받아써서 글자가 맞는 것만."""
    work = os.path.join(HOME, "work", f"fxn_{nr['name']}_{uuid.uuid4().hex[:4]}")
    os.makedirs(work, exist_ok=True)
    vid = None
    try:
        sample_parts = []
        for k, src in enumerate(nr["clone_from"]):
            w, _ = fx_sentence_wav(src["take"], src["texts"], work, f"c{k}")
            sample_parts.append(w)
        lst = os.path.join(work, "l.txt")
        with open(lst, "w", encoding="utf-8") as f:
            for pp in sample_parts:
                f.write(f"file '{pp}'\n")
        sample = os.path.join(work, "sample.mp3")
        ff("-f", "concat", "-safe", "0", "-i", lst, "-ac", "1", "-ar", "44100", "-b:a", "192k", sample)
        sm16 = os.path.join(work, "s16.wav")
        ff("-i", sample, "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", sm16)
        ref_rms = lf_rms(lf_wav_mono16(sm16))
        vid = el_clone(sample, f"nyx_tmp_narr_{uuid.uuid4().hex[:4]}")
        best, why = None, []
        for n in range(3):
            mp3 = os.path.join(work, f"n{n}.mp3")
            with open(mp3, "wb") as f:
                f.write(lf_tts(vid, nr["text"], 2000 + n * 41))
            c16 = os.path.join(work, f"n{n}_16.wav")
            ff("-i", mp3, "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", c16)
            _, ww = stt_words(c16)
            heard = " ".join(w["w"] for w in ww)
            ok_, wy = lf_same(heard, nr["text"])
            if ok_:
                best = (mp3, lf_rms(lf_wav_mono16(c16)), heard)
                break
            why.append(f"{n + 1}번 {wy}: {heard}")
        if not best:
            raise RuntimeError(f"{nr['name']} 받아쓰기가 대본과 맞지 않음 — " + " / ".join(why))
        gain = max(0.25, min(4.0, (ref_rms / best[1]) if ref_rms and best[1] else 1.0))
        out = os.path.join(outdir, f"{tag}_{nr['name']}.wav")
        ff("-i", best[0], "-af", f"volume={gain:.3f}", "-ac", "2", "-ar", "48000", "-c:a", "pcm_s16le", out)
        m4a = os.path.join(work, "p.m4a")
        ff("-i", out, "-c:a", "aac", "-b:a", "128k", m4a)
        pv = storage_upload(f"{sid}/E{epno:02d}/fixpack/{tag}_{nr['name']}_{uuid.uuid4().hex[:6]}.m4a", m4a, "audio/mp4")
        log_cost("audio", "elevenlabs", "eleven_multilingual_v2", {"characters": len(nr["text"]) * 3}, episode_id=ep, outcome="success", note=f"수정본 내레이션 {nr['name']}")
        return {"preview": pv, "heard": best[2], "secs": round(media_secs(out), 2), "file": os.path.basename(out)}
    finally:
        if vid:
            el_voice_delete(vid)
        shutil.rmtree(work, ignore_errors=True)


def fx_revoice(it, src, work):
    """그림은 그대로, 대사 한 줄 전체를 그 인물 목소리로 다시 읽혀 원래 말하던 구간(첫 말~끝 말)에 길이를 맞춰 넣는다 → 구간 영상(mkv).
    단어마다 맞추기(line_fix)가 말 빠르기 차이로 안 될 때(12/24 '아이고, 가여워라'). 늘이기·줄이기는 1.35배 안에서만."""
    a, b = max(0.0, it["from"] - 1), min(media_secs(src), it["to"] + 1)
    seg = os.path.join(work, "rv_seg.mkv")
    ff("-ss", f"{a:.3f}", "-i", src, "-t", f"{b - a:.3f}", "-c:v", "libx264", "-preset", "veryfast", "-crf", "12", "-pix_fmt", "yuv420p",
       "-c:a", "pcm_s16le", "-ar", "48000", "-ac", "2", seg)
    sp = split_voice_sfx(seg, work, it["name"])
    if not sp:
        raise RuntimeError("그 구간에 소리가 없습니다")
    voice, sfx = sp
    v16 = os.path.join(work, "rv_v16.wav")
    ff("-i", voice, "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", v16)
    _, words = stt_words(v16)
    lo, hi = it["from"] - a - 0.3, it["to"] - a + 0.3
    ow = [w for w in words if w["s"] >= lo and w["e"] <= hi]
    if not ow:
        raise RuntimeError(f"구간에서 말소리를 찾지 못했습니다: {' '.join(w['w'] for w in words)}")
    S, E = ow[0]["s"], ow[-1]["e"]
    before = " ".join(w["w"] for w in ow)
    osm = lf_wav_mono16(v16)
    o16 = os.path.join(work, "rv_o16.wav")
    ff("-ss", f"{S:.3f}", "-t", f"{E - S:.3f}", "-i", v16, "-c:a", "pcm_s16le", o16)
    oseg = lf_wav_mono16(o16)
    of0, orms = lf_f0(oseg), lf_rms(oseg)
    vid = None
    try:
        parts = []
        for k, cf in enumerate(it["clone_from"]):
            w_, _ = fx_sentence_wav(cf["take"], cf["texts"], work, f"rc{k}")
            parts.append(w_)
        lst = os.path.join(work, "rv_l.txt")
        with open(lst, "w", encoding="utf-8") as f:
            for pp in parts:
                f.write(f"file '{pp}'\n")
        sample = os.path.join(work, "rv_sample.mp3")
        ff("-f", "concat", "-safe", "0", "-i", lst, "-ac", "1", "-ar", "44100", "-b:a", "192k", sample)
        vid = el_clone(sample, f"nyx_tmp_rv_{uuid.uuid4().hex[:4]}")
        why = []
        for n in range(4):
            mp3 = os.path.join(work, f"rv{n}.mp3")
            with open(mp3, "wb") as f:
                f.write(lf_tts(vid, it["line"], 3000 + n * 53))
            tr = os.path.join(work, f"rv{n}_tr.wav")   # 앞뒤 무음 잘라 말만
            ff("-i", mp3, "-af", "silenceremove=start_periods=1:start_threshold=-45dB,areverse,silenceremove=start_periods=1:start_threshold=-45dB,areverse",
               "-ac", "1", "-ar", "48000", "-c:a", "pcm_s16le", tr)
            c16 = os.path.join(work, f"rv{n}_16.wav")
            ff("-i", tr, "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", c16)
            _, nw = stt_words(c16)
            heard = " ".join(w["w"] for w in nw)
            ok_, wy = lf_same(heard, it["line"])
            if not ok_:
                why.append(f"{n + 1}번 글자 다름({wy}): {heard}")
                continue
            ratio = (E - S) / max(0.2, media_secs(tr))
            if not 0.74 <= ratio <= 1.35:
                why.append(f"{n + 1}번 길이 차이 {ratio:.2f}배")
                continue
            fit = os.path.join(work, f"rv{n}_fit.wav")
            lf_stretch(tr, fit, ratio)
            f16 = os.path.join(work, f"rv{n}_f16.wav")
            ff("-i", fit, "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", f16)
            fsm = lf_wav_mono16(f16)
            nf0, nrms = lf_f0(fsm), lf_rms(fsm)
            semi = 12 * math.log2(of0 / nf0) if of0 and nf0 else 0.0
            semi = semi - 12 * round(semi / 12)
            gain = max(0.25, min(4.0, (orms / nrms) if orms and nrms else 1.0))
            af = f"volume={gain:.3f}"
            if 0.5 < abs(semi) <= 6:
                k_ = 2 ** (semi / 12)
                af = f"asetrate={int(48000 * k_)},aresample=48000,atempo={1 / k_:.5f}," + af
            adj = os.path.join(work, f"rv{n}_adj.wav")
            L = int(round((E - S) * 48000))
            ff("-i", fit, "-af", af + f",apad=whole_len={L},atrim=end_sample={L}", "-ac", "2", "-ar", "48000", "-c:a", "pcm_s16le", adj)
            F, A, B = 0.03, S - 0.03, E + 0.03
            full = os.path.join(work, f"rv{n}_full.wav")
            ff("-i", seg, "-i", sfx, "-i", adj, "-filter_complex",
               f"[0:a]aresample=48000,aformat=channel_layouts=stereo,volume='1-clip(min((t-{A:.3f})/{F},({B:.3f}-t)/{F}),0,1)':eval=frame[o];"
               f"[1:a]volume='clip(min((t-{A:.3f})/{F},({B:.3f}-t)/{F}),0,1)':eval=frame[s];"
               f"[2:a]adelay={int(round(S * 1000))}|{int(round(S * 1000))}[n];[o][s][n]amix=inputs=3:normalize=0:duration=first[m]",
               "-map", "[m]", "-ac", "2", "-ar", "48000", "-c:a", "pcm_s16le", full)
            chk = os.path.join(work, f"rv{n}_chk.wav")
            ff("-i", full, "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", chk)
            _, cw = stt_words(chk)
            ch = " ".join(w["w"] for w in cw if w["e"] > S - 0.2 and w["s"] < E + 0.2)
            ok2, wy2 = lf_same(ch, it["line"])
            if not ok2:
                why.append(f"{n + 1}번 넣은 뒤 받아쓰기 다름({wy2}): {ch}")
                continue
            out = os.path.join(work, "rv_out.mkv")
            ff("-i", seg, "-i", full, "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-c:a", "pcm_s16le", out)
            return out, f"원래 영상 {a:.1f}~{b:.1f}초 그대로 · 대사 ‘{before}’ → ‘{ch}’ (말 구간 {S + a:.2f}~{E + a:.2f}초에 맞춤, 길이 ×{ratio:.2f}, 높이 {semi:+.1f}반음)"
        raise RuntimeError("기준을 넘는 소리를 만들지 못함 — " + " / ".join(why))
    finally:
        if vid:
            el_voice_delete(vid)


@task("fix_pack")
def t_fix_pack(t):
    import zipfile
    p = t.get("payload") or {}
    pid, tag = p["project_id"], p.get("tag") or "E01"
    ed = rpc("agent_get_edit", p_token=TOKEN, p_project=pid) or {}
    epi = ed.get("episode") or {}
    ep, epno, sid = epi.get("id") or t.get("episode_id"), int(epi.get("number") or 0), epi.get("series_id") or "series"
    tl = (ed.get("project") or {}).get("timeline") or {}
    takes = ed.get("takes") or {}
    ctx = rpc("agent_context", p_token=TOKEN, p_episode=ep) or {}
    fp = tl.get("fix_pack") or {}
    if fp.get("id") != p.get("id"):
        fp = fx_state_save(pid, None, {"id": p.get("id"), "status": "making", "items": {}, "narr": {}, "started": datetime.now().isoformat(timespec="seconds"),
                                       "list": [{"name": x["name"], "title": x.get("title", "")} for x in p.get("items") or []]
                                       + [{"name": x["name"], "title": x.get("title", "")} for x in p.get("narr") or []]})
    outdir = os.path.join(HOME, "work", f"{tag}_fix_v1_{(p.get('id') or 'x')[:6]}")
    os.makedirs(outdir, exist_ok=True)
    clip_take = {c["id"]: c.get("take_id") for c in tl.get("clips") or []}
    clip_cut = {c["id"]: c.get("cut_id") for c in tl.get("clips") or []}
    done, fails, mine = [], [], {}
    for it in p.get("items") or []:   # 먼저 새로 만들 것을 모두 맡긴다(차례로 기다리지 않게) — 이미 맡긴 것은 건너뜀
        cur = (fp.get("items") or {}).get(it["name"]) or {}
        if it.get("kind") in ("line", "revoice") or cur.get("status") == "ready" or cur.get("request_id"):
            continue
        try:
            for n, vf in (it.get("voice_from") or {}).items():
                vf["take"] = clip_take.get(vf.get("clip")) or vf.get("take")
            btk = takes.get(clip_take.get(it["clip"])) or rpc("agent_get_take", p_token=TOKEN, p_id=clip_take.get(it["clip"])) or {}
            bcut = rpc("agent_get_cut", p_token=TOKEN, p_id=clip_cut.get(it["clip"]) or btk.get("cut_id")) or {}
            fx_generate(t, ctx, pid, it, bcut, fp, submit_only=True)
        except Retry:
            raise
        except Exception as ex:
            log(f"영상 수정본 {it['name']} 맡기기 실패: {ex}")
            fx_state_save(pid, it["name"], {"status": "failed", "error": f"맡기기 실패: {str(ex)[:300]}", "submit_failed": True})
        fp = fx_state_save(pid, None, {})
    for it in p.get("items") or []:
        name = it["name"]
        cur = (fp.get("items") or {}).get(name) or {}
        if cur.get("status") == "ready" and os.path.exists(os.path.join(outdir, f"{tag}_{name}_{it.get('ver') or 'v1'}.mp4")):
            done.append(name)
            continue
        if cur.get("status") == "ready" and it.get("kind") not in ("line", "revoice") and not cur.get("request_id"):
            done.append(name)   # 이미 만든 것: 이 컴퓨터에 파일이 없어도 다시 결제해 만들지 않는다(묶음에서만 빠짐)
            log(f"{name}: 이미 완료 — 이 컴퓨터에 파일이 없고 요청 번호도 없어 다시 만들지 않음")
            continue
        if cur.get("submit_failed") and not cur.get("request_id"):
            fails.append(f"{name}: {cur.get('error')}")
            continue
        try:
            base_take = clip_take.get(it["clip"])
            btk = takes.get(base_take) or rpc("agent_get_take", p_token=TOKEN, p_id=base_take) or {}
            bsrc = take_source(base_take, btk)
            if it.get("kind") == "revoice":
                for cf in it["clone_from"]:
                    cf["take"] = clip_take.get(cf.get("clip")) or cf.get("take")
                wk = os.path.join(HOME, "work", f"fxr_{name}_{uuid.uuid4().hex[:4]}")
                os.makedirs(wk, exist_ok=True)
                try:
                    progress(f"{name}: 그림은 그대로, 대사만 다시 녹음하는 중")
                    seg, note = fx_revoice(it, bsrc, wk)
                    pub = fx_finish(it, seg, bsrc, outdir, tag, sid, epno)
                    pub["note"] = note
                finally:
                    shutil.rmtree(wk, ignore_errors=True)
            elif it.get("kind") == "line":   # 그림은 그대로, 대사만: 대사 고치기(line_fix) 후보 중 가장 잘 맞은 것의 그 구간
                ed2 = rpc("agent_get_edit", p_token=TOKEN, p_project=pid) or {}
                lf = next((x for x in ((ed2.get("project") or {}).get("timeline") or {}).get("line_fixes") or [] if x.get("id") == it["line_fix"]), None)
                if not lf or lf.get("status") == "making":
                    if waited(t) < 40 * 60:
                        raise Retry(60, f"{name}: 대사 고치기가 끝나기를 기다리는 중")
                    raise RuntimeError(f"{name}: 대사 고치기 결과가 없습니다")
                if lf.get("status") == "failed" or not lf.get("cands"):
                    raise RuntimeError(f"{name}: 대사 고치기 실패 — {lf.get('error') or lf.get('fails')}")
                cd = sorted(lf["cands"], key=lambda c: c.get("diff_ms") or 99)[0]
                ltk = rpc("agent_get_take", p_token=TOKEN, p_id=cd["take_id"]) or {}
                lsrc = take_source(cd["take_id"], ltk)
                a, b = max(0.0, it["from"] - 1), min(media_secs(lsrc), it["to"] + 1)
                pub = fx_finish(it, lsrc, bsrc, outdir, tag, sid, epno, a, b)
                pub["note"] = f"원래 영상 {a:.1f}~{b:.1f}초 · ‘{lf.get('before')}’ → ‘{lf.get('after')}’ (입 모양 어긋남 {cd.get('diff_ms')}ms)"
            else:
                bcut = rpc("agent_get_cut", p_token=TOKEN, p_id=clip_cut.get(it["clip"]) or btk.get("cut_id")) or {}
                if it.get("voice_from"):
                    for n, vf in it["voice_from"].items():
                        vf["take"] = clip_take.get(vf.get("clip")) or vf.get("take")
                raw, gtake = fx_generate(t, ctx, pid, it, bcut, fx_state_save(pid, None, {}))
                pub = fx_finish(it, raw, bsrc, outdir, tag, sid, epno)
                pub["take_id"] = gtake
            mine[name] = {"status": "ready", "error": None, **pub, "at": datetime.now().isoformat(timespec="seconds")}
            fp = fx_state_save(pid, name, mine[name])
            done.append(name)
            log(f"영상 수정본 {name} 완료: {pub.get('secs')}초 · {pub.get('size')} · {pub.get('fps')}fps")
        except Retry:
            raise
        except Exception as ex:
            fails.append(f"{name}: {str(ex)[:200]}")
            log(f"영상 수정본 {name} 실패: {ex}\n{traceback.format_exc()}")
            mine[name] = {"status": "failed", "error": str(ex)[:400]}
            fp = fx_state_save(pid, name, mine[name])
    for nr in p.get("narr") or []:
        cur = (fp.get("narr") or {}).get(nr["name"]) or {}
        if cur.get("status") == "ready" and os.path.exists(os.path.join(outdir, f"{tag}_{nr['name']}.wav")):
            continue
        try:
            progress(f"{nr['name']}: {nr.get('speaker')} 목소리로 녹음하는 중")
            for src in nr["clone_from"]:
                src["take"] = clip_take.get(src.get("clip")) or src.get("take")
            r = fx_narration(ctx, nr, outdir, tag, sid, epno, ep)
            ed3 = rpc("agent_get_edit", p_token=TOKEN, p_project=pid) or {}
            tl3 = (ed3.get("project") or {}).get("timeline") or {}
            tl3.setdefault("fix_pack", {}).setdefault("narr", {})[nr["name"]] = {"status": "ready", **r, "text": nr["text"], "speaker": nr.get("speaker")}
            rpc("agent_save_edit", p_token=TOKEN, p_project=pid, p_timeline=tl3)
            fp = tl3["fix_pack"]
        except Exception as ex:
            fails.append(f"{nr['name']}: {str(ex)[:200]}")
            ed3 = rpc("agent_get_edit", p_token=TOKEN, p_project=pid) or {}
            tl3 = (ed3.get("project") or {}).get("timeline") or {}
            tl3.setdefault("fix_pack", {}).setdefault("narr", {})[nr["name"]] = {"status": "failed", "error": str(ex)[:400], "text": nr["text"]}
            rpc("agent_save_edit", p_token=TOKEN, p_project=pid, p_timeline=tl3)
            fp = tl3["fix_pack"]
    # 묶기 전 확인: 영상 24fps(원래 컷과 같은 fps) · 모든 소리 WAV 48kHz 스테레오 · 이름은 영문
    probs = []
    pk = re.sub(r"[^A-Za-z0-9_\-]", "", p.get("pack") or "fix_v1") or "fix_v1"
    want = tuple(f"{tag}_{x['name']}_{x.get('ver') or 'v1'}" for x in (p.get("items") or [])) + tuple(f"{tag}_{x['name']}." for x in (p.get("narr") or []))
    keep_files = [fn for fn in sorted(os.listdir(outdir)) if fn.startswith(want)]   # 이번 목록에 있는 것만 묶는다(빠진 예전 수정본 제외)
    for fn in keep_files:
        full = os.path.join(outdir, fn)
        if not re.fullmatch(r"[A-Za-z0-9_\-.]+", fn):
            probs.append(f"{fn}: 영문 이름 아님")
        mi = media_info(full)
        if fn.endswith(".wav") and (mi.get("rate") != 48000 or mi.get("ch") != 2):
            probs.append(f"{fn}: {mi.get('rate')}Hz {mi.get('ch')}ch")
        if fn.endswith(".mp4") and round(mi.get("fps") or 0) != 24:
            probs.append(f"{fn}: {mi.get('fps')}fps")
    zinfo = None
    if keep_files:
        zpath = os.path.join(HOME, "work", f"{tag}_{pk}_{uuid.uuid4().hex[:6]}.zip")
        with zipfile.ZipFile(zpath, "w", zipfile.ZIP_STORED, allowZip64=True) as z:
            for fn in keep_files:
                z.write(os.path.join(outdir, fn), f"{tag}_{pk}/{fn}")
        zinfo = storage_upload_parts(f"{sid}/E{epno:02d}/fixpack/{tag}_{pk}_{uuid.uuid4().hex[:6]}.zip", zpath, "application/zip")
        zinfo["name"] = f"{tag}_{pk}.zip"
        try:
            os.remove(zpath)
        except OSError:
            pass
    fin = fx_state_save(pid, None, {})   # 그 사이 편집 화면 저장이 덮었어도 이번 결과는 다시 적는다
    fi = fin.get("items") or {}
    fx_state_save(pid, None, {"items": {**fi, **{k: {**(fi.get(k) or {}), **v} for k, v in mine.items()}}, "status": "ready" if not fails else "partial", "zip": zinfo, "problems": probs, "fails": fails,
                              "files": keep_files, "list": [{"name": x["name"], "title": x.get("title", "")} for x in (p.get("items") or []) + (p.get("narr") or [])], "finished": datetime.now().isoformat(timespec="seconds")})
    notify(f"{tag} 수정본 묶음 " + ("완료" if not fails else f"일부 실패 {len(fails)}건"),
           f"완료 {len(done)}개" + (f" · 실패: {' / '.join(fails)[:300]}" if fails else "") + " — 편집 탭에서 보고 받을 수 있습니다", "info" if not fails else "warning")
    return f"수정본 {len(done)}개 · 내레이션 {len(p.get('narr') or [])}개" + (f" · 실패 {len(fails)}: {' / '.join(fails)[:300]}" if fails else "") + (f" · 확인 문제 {probs}" if probs else "")


# ================= 결과물 자동 점검(대표 요청 12/24): 초마다 화면·소리를 재서 이상한 곳을 표로 =================
# 검은 화면 · 긴 무음 · 컷 이음새 소리 크기 튐 · 대사 두 번/안 들림(받아쓰기) · 같은 인물 목소리 높이 튐 · 1초마다 장면 모음(사람이 눈으로 확인)
def qc_speaker_of(text, cands):
    n = lf_norm(text)
    best, br = None, 0.0
    for spk, line in cands:
        ln = lf_norm(line)
        if not ln or not n:
            continue
        r = 1.0 if n in ln else (len(set(n) & set(ln)) / max(1, len(set(n))))
        if r > br:
            best, br = spk, r
    return best if br >= 0.7 else None


@task("qc_scan")
def t_qc_scan(t):
    p = t.get("payload") or {}
    r = rpc("agent_get_render", p_token=TOKEN, p_id=p["render_id"])
    if not r or not (r.get("files") or {}).get("preview"):
        raise RuntimeError("점검할 결과물(미리보기 파일)을 찾지 못했습니다")
    pid = r["project_id"]
    ed = rpc("agent_get_edit", p_token=TOKEN, p_project=pid) or {}
    takes = ed.get("takes") or {}
    tl = r.get("timeline") or {}
    tl = {**tl, "clips": [c for c in tl.get("clips") or [] if c.get("take_id") in takes]}
    clips, total, subs = tl_layout(tl)
    covers, vos = tl_extras(tl, clips, total)
    work = os.path.join(HOME, "work", f"qc_{t['id'][:8]}")
    os.makedirs(work, exist_ok=True)
    issues = []
    add = lambda at, kind, text, level="warn": issues.append({"t": round(float(at), 2), "kind": kind, "text": text[:300], "level": level})
    try:
        progress("결과물 받는 중")
        src = fetch_to(storage_signed_url("takes", r["files"]["preview"], 1800), os.path.join(work, "src.mp4"))
        dur = media_secs(src)
        # 1) 검은 화면 · 무음
        progress("검은 화면·무음 찾는 중")
        rr = subprocess.run([ffmpeg(), "-hide_banner", "-i", src, "-vf", "blackdetect=d=0.4:pix_th=0.10", "-af", "silencedetect=noise=-45dB:d=1.2",
                             "-f", "null", "-"], capture_output=True, timeout=900)
        log_t = (rr.stderr or b"").decode("utf-8", "replace")
        for m in re.finditer(r"black_start:([\d.]+) black_end:([\d.]+)", log_t):
            a, b = float(m.group(1)), float(m.group(2))
            add(a, "검은 화면", f"{a:.1f}~{b:.1f}초 화면이 검게 나옵니다({b - a:.1f}초)" + (" — 맨 끝이면 괜찮음" if b > dur - 0.3 else ""), "info" if b > dur - 0.3 else "warn")
        for m in re.finditer(r"silence_start: ([\d.]+)[\s\S]*?silence_end: ([\d.]+)", log_t):
            a, b = float(m.group(1)), float(m.group(2))
            add(a, "무음", f"{a:.1f}~{b:.1f}초 소리가 거의 없습니다({b - a:.1f}초)", "info")
        # 2) 컷 이음새 소리 크기 튐
        progress("컷 이음새 소리 크기 재는 중")
        w16 = os.path.join(work, "a16.wav")
        ff("-i", src, "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", w16)
        sm = lf_wav_mono16(w16)
        def db(a, b):
            seg = sm[max(0, int(a * 16000)):max(0, int(b * 16000))]
            if not seg:
                return -90.0
            v = (sum(x * x for x in seg[::4]) / max(1, len(seg[::4]))) ** 0.5
            return 20 * math.log10(max(v, 1e-5))
        for c in clips[1:]:
            st = c["start"]
            d1, d2 = db(st - 1.0, st - 0.05), db(st + 0.05, st + 1.0)
            if abs(d1 - d2) > 10 and max(d1, d2) > -40:
                add(st, "소리 크기 튐", f"{st:.1f}초 컷이 바뀔 때 소리 크기가 {d1:.0f}dB → {d2:.0f}dB로 크게 달라집니다", "warn")
        # 3) 받아쓰기: 대사 두 번 · 안 들림
        progress("대사 받아쓰는 중(중복·누락)")
        sp = split_voice_sfx(src, work, "qc")
        voice = sp[0] if sp else src
        v16 = os.path.join(work, "v16.wav")
        ff("-i", voice, "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", v16)
        _, words = stt_words(v16)
        log_cost("audio", "elevenlabs", "speech-to-text", {"seconds": round(dur, 1)}, episode_id=(ed.get("episode") or {}).get("id"), outcome="success", note="결과물 자동 점검")
        wn = [(lf_norm(w["w"]), w["s"], w["e"]) for w in words]
        seen = {}
        for i in range(len(wn) - 2):
            key = "".join(x[0] for x in wn[i:i + 3])
            if len(key) < 6:
                continue
            if key in seen and wn[i][1] - seen[key] < 30 and wn[i][1] - seen[key] > 1.5:
                add(wn[i][1], "대사 두 번", f"{seen[key]:.1f}초에 나온 말 ‘{' '.join(w['w'] for w in words[i:i + 3])}’이 {wn[i][1]:.1f}초에 또 들립니다", "warn")
            seen.setdefault(key, wn[i][1])
        flat = "".join(x[0] for x in wn)
        for s in subs:
            n = lf_norm(s["text"])
            if len(n) < 3:
                continue
            near = "".join(x[0] for x in wn if x[2] > s["start"] - 2 and x[1] < s["end"] + 2)
            k, ratio = lf_best(list(near), n) if near else (-1, 0)
            if ratio < 0.55:
                add(s["start"], "대사 안 들림", f"{s['start']:.1f}초 자막 ‘{s['text']}’이 그 자리에서 들리지 않습니다(받아쓰기: ‘{near[:30]}’)", "warn")
        # 4) 같은 인물 목소리 높이
        progress("인물별 목소리 높이 재는 중")
        cands = []
        for tk in takes.values():
            for ln in (tk.get("dialogue") or "").split("\n"):
                if ":" in ln:
                    a_, b_ = ln.split(":", 1)
                    cands.append((re.sub(r"\s*\(.*?\)", "", a_).strip(), b_.strip()))
        for v in vos:
            if v.get("speaker") and v.get("text"):
                cands.append((v["speaker"], v["text"]))
        vsm = lf_wav_mono16(v16)
        lines = {}
        for s in subs:
            spk = qc_speaker_of(s["text"], cands)
            if not spk or s["end"] - s["start"] < 0.6:
                continue
            seg = vsm[int(s["start"] * 16000):int(s["end"] * 16000)]
            f0 = lf_f0(seg[::1]) if seg else 0
            if f0:
                lines.setdefault(spk, []).append({"t": round(s["start"], 2), "f0": round(f0, 1), "text": s["text"]})
        for spk, ls in lines.items():
            if len(ls) < 3:
                continue
            med = sorted(x["f0"] for x in ls)[len(ls) // 2]
            for x in ls:
                f = x["f0"]
                while f > med * 1.5:   # 높이 재기의 옥타브(2배·반) 실수는 접어서 본다
                    f /= 2
                while f < med / 1.5:
                    f *= 2
                x["f0_fold"] = round(f, 1)
                dv = (f - med) / med
                if abs(dv) > 0.3:
                    add(x["t"], "목소리 튐", f"{x['t']:.1f}초 {spk} ‘{x['text']}’ 목소리 높이 {x['f0']:.0f}Hz — 이 인물 평소({med:.0f}Hz)보다 {dv * 100:+.0f}% (외침·속삭임이면 정상일 수 있음 — 귀로 확인)", "warn")
        # 5) 1초마다 장면 모음(눈 확인용)
        progress("1초마다 장면 모음 만드는 중")
        sheets, per = [], 30
        sid = (ed.get("episode") or {}).get("series_id") or "series"
        for k in range(0, int(math.ceil(dur)), per):
            jpg = os.path.join(work, f"sheet_{k:04d}.jpg")
            ff("-ss", f"{k}", "-i", src, "-t", f"{per}", "-vf", "fps=1,scale=150:-2,tile=10x3", "-frames:v", "1", "-q:v", "4", jpg)
            sheets.append({"from": k, "path": storage_upload(f"{sid}/qc/{p['render_id'][:8]}_{k:04d}_{uuid.uuid4().hex[:4]}.jpg", jpg, "image/jpeg")})
        issues.sort(key=lambda x: x["t"])
        ed2 = rpc("agent_get_edit", p_token=TOKEN, p_project=pid) or {}
        tl2 = (ed2.get("project") or {}).get("timeline") or {}
        tl2["qc"] = {"render_id": p["render_id"], "at": datetime.now().isoformat(timespec="seconds"), "secs": round(dur, 2), "issues": issues,
                     "sheets": sheets, "voices": lines, "clips": [{"start": c["start"], "code": (takes.get(c["take_id"]) or {}).get("code")} for c in clips]}
        rpc("agent_save_edit", p_token=TOKEN, p_project=pid, p_timeline=tl2)
        warn = [x for x in issues if x["level"] == "warn"]
        return f"점검 끝: 확인할 곳 {len(warn)}개(참고 {len(issues) - len(warn)}개) · 장면 모음 {len(sheets)}장"
    finally:
        shutil.rmtree(work, ignore_errors=True)


def run_task(tk):
    kind = tk["kind"]
    CURRENT["task"] = tk
    log(f"제작 작업 시작: {kind} ({tk['id']})")
    try:
        result = TASKS[kind](tk)
        if not still_mine(tk):
            raise TaskLost()
        rpc("agent_task_update", p_token=TOKEN, p_id=tk["id"], p_status="done", p_progress="완료", p_result=str(result or "완료"))
        log(f"제작 작업 완료: {kind} · {result}")
    except TaskLost:
        log(f"이 컴퓨터가 잠시 끊긴 사이 다른 컴퓨터가 이 일({kind})을 다시 맡았습니다 → 여기서 한 결과는 저장하지 않고 멈춥니다")
    except Retry as r:
        log(f"잠시 뒤 다시: {kind}: {r.why}")
        try:   # 기다림은 시도 횟수에 세지 않는다(DB 650 이후). 옛 DB면 예전 방식으로
            rpc("agent_task_update", p_token=TOKEN, p_id=tk["id"], p_status="queued", p_progress=r.why[:200], p_retry_in=int(r.seconds), p_wait=True)
        except Exception:
            rpc("agent_task_update", p_token=TOKEN, p_id=tk["id"], p_status="queued", p_progress=r.why[:200], p_retry_in=int(r.seconds))
    except Exception as e:
        log(f"제작 작업 실패: {kind}: {e}\n{traceback.format_exc()}")
        # 일시적인 문제(인터넷 끊김·서비스 붐빔·5xx·시간 초과·재시작)는 실패로 띄우지 않고 조용히 다시 한다(최대 3번)
        if is_transient(str(e)) and (tk.get("attempts") or 1) < 4:   # 영상 생성도: 다시 집으면 이미 맡긴 요청을 이어서 기다림(새 결제 없음)
            wait = 30 * (tk.get("attempts") or 1)
            if kind in ("photo_design", "photo_set"):
                did = (tk.get("payload") or {}).get("design_id")
                try:
                    rpc("agent_update_photo_design", p_token=TOKEN, p_id=did, p={"status": "training" if kind == "photo_set" else "queued"})
                except Exception:
                    pass
            rpc("agent_task_update", p_token=TOKEN, p_id=tk["id"], p_status="queued", p_progress=f"일시적인 문제로 {wait}초 뒤 자동으로 다시 합니다({str(e)[:80]})", p_retry_in=wait)
            return
        retry = 120 if (tk.get("attempts") or 1) < 2 and kind in ("store", "video_review") else None
        rpc("agent_task_update", p_token=TOKEN, p_id=tk["id"], p_status="failed", p_error=str(e)[:1500], p_retry_in=retry)
        # 바이블 보조 작업은 하나하나 알림을 울리지 않는다: 지시 탭 적용 대기함 '실패'에 원인과 함께 모이고 거기서 다시 시도
        if kind not in QUIET_FAIL and (kind in ("writers_room", "director") or retry is None):
            notify(f"작업 실패: {TASK_NAME.get(kind, kind)}", f"원인: {str(e)[:260]}\n이렇게 하세요: {fail_hint(str(e))}\n(제작 탭 빨간 상자·지시 탭 '실패'에서 바로 다시 시도할 수 있습니다)", "warning")
    finally:
        CURRENT["task"] = None


def is_transient(e):
    """다시 하면 대부분 되는 오류인가(인터넷·서비스 붐빔·서버 오류·시간 초과).
    단, Higgsfield 생성·얼굴 학습이 '시간 초과'된 것은 다시 하면 새로 결제되므로 자동 반복하지 않는다(대표가 확인 후 다시 시도)."""
    if re.search(r"(생성|학습) 시간 초과", e):
        return False
    return bool(re.search(r"(URLError|Connection|connection|reset|refused|Temporary failure|Name or service|timed out|timeout|시간 초과|"
                          r"(?:실패|failed|error|Error|오류|HTTP|status|code|응답)\D{0,10}(429|500|502|503|504|520|522|524|529)\b|overloaded|rate.?limit|SSL|EOF occurred|RemoteDisconnected|IncompleteRead|"
                          r"Remote end closed|BrokenPipe|주소를 찾지 못함|후보가 만들어지지 않았습니다)", e))


def fail_hint(e):
    """실패 알림에 붙일 '대표가 할 일' 한 줄(대시보드 explainFail과 같은 기준)."""
    rules = [(r"확정된 대본이 없", "대본 탭에서 정리본(또는 원고)을 확정한 뒤 다시 시도"),
             (r"키가 없|401|403|Unauthorized|invalid.*key", "설정 → API 키를 다시 넣고 '연결 시험' 후 다시 시도"),
             (r"402|잔액|credit|insufficient|quota|balance", "원인에 적힌 서비스(Higgsfield·ElevenLabs·Claude) 충전 후 다시 시도"),
             (r"429|rate.?limit|overloaded|529", "몇 분 뒤 다시 시도(서비스가 잠시 붐빔)"),
             (r"시간 초과|timeout|timed out", "다시 시도, 계속되면 에이전트 탭에서 그 컴퓨터 재시작"),
             (r"nsfw|safety|moderation", "컷 카드 '감독에게 수정 요청'으로 표현을 순화한 뒤 다시 생성"),
             (r"ffmpeg", "에이전트 탭에서 그 컴퓨터 재시작 후 다시 시도"),
             (r"묘사", "바이블에서 그 항목 묘사를 한글로 자세히 고치기(고치면 자동으로 다시 돎)"),
             (r"JSON|형식|만들지 못했", "다시 시도(대부분 해결). 두 번 이상 같으면 원인 문구를 개발에 전달")]
    for pat, how in rules:
        if re.search(pat, e, re.I):
            return how
    return "다시 시도. 같은 원인으로 또 실패하면 원인 문구를 개발(Claude)에 전달"


QUIET_FAIL = {"coord_review", "bible_prompt", "photo_describe", "bible_place", "photo_design", "prep_cut"}
TASK_NAME = {"auto_run": "자동 실행", "gpt_cast": "GPT 인물 자동생성", "balance_check": "잔액 조회", "cut_review": "컷 감수(감정·영상)", "coord_review": "코디네이터 감수", "upscale": "1080p 업그레이드", "bgm": "배경음악 만들기", "bgm_plan": "감독 배경음악 설계", "bgm_make": "배경음악 큐 만들기", "intro_plan": "소개자막 자리 잡기", "sub_sync": "자막 말에 맞추기", "line_fix": "대사 한 문장 다시 녹음", "fix_pack": "영상 수정본 묶음", "qc_scan": "결과물 자동 점검", "bible_suggest": "작가실 추천(스타일·음악)", "api_check": "실제 연결 점검", "bible_prompt": "코디네이터: 영어 프롬프트", "bible_extract": "대본에서 필요 항목 찾기", "photo_describe": "사진 보고 묘사 쓰기", "bible_place": "넣을 화·씬 추천", "photo_design": "사진 디자인", "photo_set": "얼굴 학습·기준 사진", "prep_cut": "컷 준비(사진·목소리)", "narration": "내레이션 만들기", "song_analyze": "노래 가사 시각 받아 적기", "assemble": "편집본 조립", "edit_command": "말로 편집", "voice_cast": "시리즈 목소리 설계", "voice_design": "목소리 후보 만들기", "voice_save": "목소리 저장", "writers_room": "작가실 정리", "director": "감독 컷 설계", "generate": "영상 생성", "store": "윈도우 보관", "video_review": "영상 감수"}


# ------------------------------------------------------------------ 본체
def main():
    global DEVICE_ID
    log(f"NYX 에이전트 v{VERSION} 시작 ({PLATFORM}, {socket.gethostname()})")
    keep_awake()
    os.makedirs(os.path.join(HOME, "work"), exist_ok=True)   # 새로 설치한 컴퓨터에서 첫 대사 파일 쓰기가 실패하던 문제
    last_error, paused = None, False
    info = {"hostname": socket.gethostname(), "os": f"{platform.system()} {platform.release()}",
            "python": platform.python_version(), "started_at": STARTED, "jobs": sorted(HANDLERS), "tasks": sorted(TASKS),
            "auto_update_minutes": UPDATE_EVERY // 60}
    try:
        with open(os.path.join(HOME, "rollback.json"), encoding="utf-8") as f:
            rb = json.load(f)
        info["rolled_back_from"] = rb.get("from")
        log(f"주의: v{rb.get('from')} 업데이트가 시작에 실패해 이전 버전으로 되돌렸습니다")
    except Exception:
        pass
    while True:
        busy = False
        try:
            info["latest_seen"] = LATEST_SEEN
            hb = rpc("agent_heartbeat", p_token=TOKEN, p_platform=PLATFORM, p_version=VERSION,
                     p_state="busy" if lanes_busy() else ("error" if last_error else ("paused" if paused else "idle")),
                     p_current_job=lanes_busy(), p_last_error=last_error, p_info=info)
            DEVICE_ID, paused = hb.get("device_id"), bool(hb.get("paused"))
            PULSE["last"] = time.time()
            QUICK["paused"] = paused
            if time.time() - PULSE.get("orphan", 0) > 600:   # 10분마다: 생성 일이 없는데 묶여 있는 컷을 '실패'로(다시 승인할 수 있게)
                PULSE["orphan"] = time.time()
                try:
                    n = rpc("agent_fix_orphan_cuts", p_token=TOKEN)
                    if n:
                        log(f"생성 일이 없어 묶여 있던 컷 {n}개를 '실패'로 돌림(다시 승인 가능)")
                except Exception:
                    pass
            if time.time() - PULSE.get("stale", 0) > 300:   # 5분마다: 10분 넘게 선택 대기인 자동생성 후보 → 추천으로 등록하고 다음으로
                PULSE["stale"] = time.time()
                threading.Thread(target=cast_stale_sweep, daemon=True).start()
            if PULSE.get("restart"):   # 신호 줄이 받아 둔 재시작·업데이트 명령
                what = PULSE["restart"]; PULSE["restart"] = False
                if what == "update":
                    check_update(force=True)
                raise Restart()
            if not QUICK.get("started"):   # 첫 연결이 된 뒤에 일 줄을 연다. 모든 제작 일은 줄에서 동시에 하고, 본체는 신호·명령·업데이트만 맡는다
                QUICK["started"] = True
                threading.Thread(target=pulse, daemon=True).start()
                lanes = [(QUICK_KINDS, "busy", "짧은 일 줄", QUICK_WORKERS),
                         (PHOTO_KINDS, "photo", "사진 줄", 2),        # 서로 다른 인물 후보·얼굴 학습
                         (GEN_KINDS, "gen", "영상 줄", 3),
                         (PREP_KINDS, "prep", "장면 사진 줄", 2),
                         (DESIGN_KINDS, "design", "컷 설계·작가실 줄", 2),
                         (VOICE_KINDS, "voice", "목소리 줄", 2),
                         (work_kinds(), "work", "일반 줄", WORK_WORKERS),   # 감수·보관·배경음악 등
                         (HEAVY_KINDS, "heavy", "편집·업스케일 줄", 1)]
                for kinds, slot, label, n in lanes:
                    for i in range(n):
                        threading.Thread(target=lane, args=(kinds, f"{slot}{i}", f"{label} {i + 1}"), daemon=True,
                                         name=f"{slot}{i}").start()
                        time.sleep(0.3)   # 줄마다 대기열 확인 시점을 흩어 둔다
                log("일 줄 시작: " + ", ".join(f"{label} {n}개" for _, _, label, n in lanes))
            last_error = None
            if os.path.exists(PENDING):  # 새 버전이 정상적으로 연결됨 → 업데이트 확정
                os.remove(PENDING)
                log(f"v{VERSION} 업데이트 확정")
            for c in hb.get("commands") or []:
                handle_command(c)
            if not paused and not QUICK.get("draining"):
                j = rpc("agent_claim_job", p_token=TOKEN, p_types=sorted(HANDLERS))
                if j and j.get("id"):
                    busy = True
                    run_job(j)
        except Restart:
            drain()
            log("재시작")
            sys.exit(0)  # 자동 시작 장치(맥 launchd / Windows 실행기)가 다시 켭니다
        except Exception as e:
            last_error = str(e)[:500]
            log(f"오류: {last_error}")
            if "invalid agent token" in last_error:
                log("토큰이 맞지 않습니다. 대시보드에서 토큰을 다시 발급하고 설치 명령을 다시 실행하세요.")
                time.sleep(300)
                continue
        # 업데이트 확인은 일이 계속 있어도 일 사이마다(10분 간격) 한다 — 바쁘면 영영 옛 버전에 머물던 문제
        try:
            if check_update():
                drain()
                log("새 버전으로 재시작")
                sys.exit(0)
        except SystemExit:
            raise
        except Exception as e:
            log(f"업데이트 확인 실패(다음에 다시 시도): {e}")
        if not busy:
            time.sleep(BEAT_SECONDS)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        log("사용자가 중지함")
