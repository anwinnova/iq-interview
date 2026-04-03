"""
main.py — FastAPI backend for IQ
Cloudinary integration:
  • All audio answers, interview videos, screenshots → uploaded to Cloudinary
  • Permanent URLs stored in DB — survive Railway restarts
  • Falls back to local path if Cloudinary not configured (localhost dev)
"""
from fastapi import FastAPI, UploadFile, File, Form, Request, Header, HTTPException
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, JSONResponse
from backend.resume import analyze_resume
from backend.interview import start_interview, next_question, generate_career_path
from backend.database import (
    register_user, login_user, logout_user, validate_token,
    get_dashboard, save_interview, get_session_detail,
    save_feedback, submit_support,
    save_recording, get_recordings,
)
from backend.cloudinary_helper import upload_file as cloud_upload
import os, uuid

app = FastAPI(title="IQ — Elite AI Interview Intelligence")

# Create local folders (used as temp staging before Cloudinary upload)
os.makedirs("uploads",     exist_ok=True)
os.makedirs("audio_files", exist_ok=True)
os.makedirs("recordings",  exist_ok=True)

app.mount("/frontend",   StaticFiles(directory="frontend"),   name="frontend")
app.mount("/audio",      StaticFiles(directory="audio_files"), name="audio")
app.mount("/recordings", StaticFiles(directory="recordings"),  name="recordings")


# ─────────────────────────────────────────────────────────────
# AUTH HELPER
# ─────────────────────────────────────────────────────────────
def require_auth(user_id: int, token: str):
    if not validate_token(user_id, token):
        raise HTTPException(
            status_code=401,
            detail="Session expired or signed in on another device. Please sign in again."
        )


# ─────────────────────────────────────────────────────────────
# PAGES
# ─────────────────────────────────────────────────────────────
@app.get("/")
def home():
    return FileResponse("frontend/index.html")

@app.get("/app")
def serve_ui():
    return FileResponse("frontend/index.html")

@app.get("/health")
def health():
    return {"status": "ok", "version": "2.0"}


# ═══════════════════════════════════════════════
# AUTH
# ═══════════════════════════════════════════════
@app.post("/api/register")
async def api_register(
    name:     str = Form(...),
    email:    str = Form(...),
    password: str = Form(...),
):
    result = register_user(name, email, password)
    if not result["ok"]:
        return JSONResponse(status_code=400, content=result)
    return result

@app.post("/api/login")
async def api_login(
    email:    str = Form(...),
    password: str = Form(...),
):
    result = login_user(email, password)
    if not result["ok"]:
        return JSONResponse(status_code=401, content=result)
    return result

@app.post("/api/logout")
async def api_logout(
    user_id: int = Form(...),
    token:   str = Form(...),
):
    require_auth(user_id, token)
    return logout_user(user_id)


# ═══════════════════════════════════════════════
# DASHBOARD
# ═══════════════════════════════════════════════
@app.get("/api/dashboard/{user_id}")
def api_dashboard(user_id: int, token: str = ""):
    require_auth(user_id, token)
    data = get_dashboard(user_id)
    if not data:
        return JSONResponse(status_code=404, content={"error": "User not found"})
    return data

@app.get("/api/session/{session_id}")
def api_session_detail(session_id: int, user_id: int, token: str = ""):
    require_auth(user_id, token)
    data = get_session_detail(session_id, user_id)
    if not data:
        return JSONResponse(status_code=404, content={"error": "Session not found"})
    return data


# ═══════════════════════════════════════════════
# RESUME
# ═══════════════════════════════════════════════
@app.post("/upload-resume/")
async def upload_resume(file: UploadFile = File(...)):
    content = await file.read()
    path    = f"uploads/{file.filename}"
    with open(path, "wb") as f:
        f.write(content)
    return analyze_resume(path)


# ═══════════════════════════════════════════════
# INTERVIEW — START
# ═══════════════════════════════════════════════
@app.post("/start-interview/")
async def start(
    role:                str  = Form(...),
    skills:              str  = Form(...),
    experience_level:    str  = Form("fresher"),
    years_of_experience: int  = Form(0),
    difficulty:          str  = Form("medium"),
    num_questions:       int  = Form(5),
    jd_text:             str  = Form(""),
    resume_text:         str  = Form(""),
    user_id:             int  = Form(0),
    token:               str  = Form(""),
    jd_file:     UploadFile   = File(None),
    resume_file: UploadFile   = File(None),
):
    if user_id and token:
        require_auth(user_id, token)

    if jd_file and jd_file.filename:
        raw = await jd_file.read()
        p   = f"uploads/jd_{jd_file.filename}"
        with open(p, "wb") as f: f.write(raw)
        try:
            import fitz
            doc = fitz.open(p)
            jd_text = "".join(pg.get_text() for pg in doc)
        except: pass

    if resume_file and resume_file.filename:
        raw = await resume_file.read()
        p   = f"uploads/res_{resume_file.filename}"
        with open(p, "wb") as f: f.write(raw)
        try:
            import fitz
            doc = fitz.open(p)
            resume_text = "".join(pg.get_text() for pg in doc)
        except: pass

    result = start_interview(
        role=role, skills=skills,
        experience_level=experience_level,
        years_of_experience=years_of_experience,
        difficulty=difficulty,
        num_questions=num_questions,
        jd_text=jd_text,
        resume_text=resume_text,
    )

    if user_id and result.get("session_id"):
        from backend.interview import sessions
        if result["session_id"] in sessions:
            sessions[result["session_id"]]["user_id"] = user_id

    return result


# ═══════════════════════════════════════════════
# INTERVIEW — NEXT QUESTION (with Cloudinary upload)
# ═══════════════════════════════════════════════
@app.post("/next-question/")
async def next_q(
    session_id:  str        = Form(...),
    file:        UploadFile = File(...),
    text_answer: str        = Form(""),   # fallback text if mic fails
):
    content = await file.read()
    print(f"[AUDIO RECEIVED] session={session_id} size={len(content)} bytes")

    # ── Save locally first (Whisper needs a local file path) ──
    ext         = os.path.splitext(file.filename or "ans.webm")[1] or ".webm"
    local_name  = f"audio_{session_id}_{uuid.uuid4().hex}{ext}"
    local_path  = f"recordings/{local_name}"
    upload_path = f"uploads/{local_name}"

    with open(local_path, "wb") as f:
        f.write(content)
    with open(upload_path, "wb") as f:
        f.write(content)

    # ── Get user_id from session ──
    from backend.interview import sessions as iv_sessions
    sess    = iv_sessions.get(session_id, {})
    uid     = sess.get("user_id", 0)

    # ── Upload to Cloudinary (async-friendly: runs in same thread, fast enough) ──
    cloud_result = cloud_upload(local_path, "audio", session_id=session_id, user_id=uid)
    cloud_url    = cloud_result["url"]
    print(f"[CLOUDINARY] audio url: {cloud_url}")

    # ── Save to DB with Cloudinary URL ──
    if uid:
        save_recording(uid, session_id, "audio", cloud_url)

    # ── Transcribe + generate next question ──
    return next_question(session_id, upload_path, text_answer.strip())


# ═══════════════════════════════════════════════
# SAVE INTERVIEW
# ═══════════════════════════════════════════════
@app.post("/api/save-interview")
async def api_save(
    user_id:       int  = Form(...),
    session_id:    str  = Form(...),
    feedback_json: str  = Form(...),
    duration_secs: int  = Form(0),
    token:         str  = Form(""),
):
    if token:
        require_auth(user_id, token)
    import json
    from backend.interview import sessions
    sess = sessions.get(session_id, {})
    try:
        feedback = json.loads(feedback_json)
        save_interview(user_id, sess, feedback, duration_secs)
        return {"ok": True}
    except Exception as e:
        return JSONResponse(status_code=500, content={"error": str(e)})


# ═══════════════════════════════════════════════
# RECORDINGS — video/screenshot from browser (with Cloudinary)
# ═══════════════════════════════════════════════
@app.post("/api/save-recording")
async def api_save_recording(
    user_id:    int        = Form(...),
    session_id: str        = Form(...),
    file_type:  str        = Form(...),   # 'video' | 'screenshot'
    token:      str        = Form(""),
    file:       UploadFile = File(...),
):
    if token:
        require_auth(user_id, token)

    content  = await file.read()
    ext      = os.path.splitext(file.filename or "")[1] or (".webm" if file_type == "video" else ".png")
    filename = f"{file_type}_{session_id}_{uuid.uuid4().hex}{ext}"
    local_path = f"recordings/{filename}"

    with open(local_path, "wb") as f:
        f.write(content)

    # Upload to Cloudinary
    cloud_result = cloud_upload(local_path, file_type, session_id=session_id, user_id=user_id)
    cloud_url    = cloud_result["url"]

    # Save the permanent Cloudinary URL to DB
    save_recording(user_id, session_id, file_type, cloud_url)

    return {
        "ok":      True,
        "url":     cloud_url,
        "provider": cloud_result.get("provider", "local"),
    }

@app.get("/api/recordings/{user_id}")
def api_get_recordings(user_id: int, token: str = "", session_id: str = ""):
    require_auth(user_id, token)
    recs = get_recordings(user_id, session_id if session_id else None)
    return {"recordings": recs}


# ═══════════════════════════════════════════════
# CAREER PATH
# ═══════════════════════════════════════════════
@app.post("/api/career-path")
async def api_career_path(
    skills:           str = Form(...),
    goal:             str = Form(...),
    experience_level: str = Form("fresher"),
):
    return generate_career_path(skills, goal, experience_level)


# ═══════════════════════════════════════════════
# RATING / FEEDBACK
# ═══════════════════════════════════════════════
@app.post("/api/rating")
async def api_rating(
    user_id: int = Form(0),
    stars:   int = Form(...),
    aspects: str = Form(""),
    comment: str = Form(""),
    email:   str = Form(""),
):
    return save_feedback(user_id, email, stars, aspects, comment)


# ═══════════════════════════════════════════════
# SUPPORT
# ═══════════════════════════════════════════════
@app.post("/api/support")
async def api_support(
    user_id: int = Form(0),
    name:    str = Form(...),
    email:   str = Form(...),
    subject: str = Form(""),
    message: str = Form(...),
):
    return submit_support(user_id, name, email, subject, message)
