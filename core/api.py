from fastapi import FastAPI, BackgroundTasks, HTTPException, Header
import re
from core import client as core_client
from handlers import uploader

app = FastAPI(title="DiskWala Telegram API")

API_KEY = "set_a_long_secret_key_here" # check in Header

def get_direct_link(url: str, cookies: str = None):
    # PASTE YOUR CURRENT DISKWALA EXTRACTOR HERE
    # This is where you must fix the error:
    # if cookies provided, add them to headers:
    # headers = {"Cookie": cookies, "User-Agent": "Mozilla/5.0"}
    # if no direct_url found -> return None
    pass

@app.post("/api/download")
async def diskwala_to_telegram(
    background_tasks: BackgroundTasks,
    data: dict,
    x_api_key: str = Header(None)
):
    if x_api_key != API_KEY:
        raise HTTPException(401, "Invalid API Key")
    
    url = data.get("diskwala_url")
    chat_id = data.get("chat_id") # where to send file
    cookies = data.get("diskwala_cookies") # FIX for your error

    direct_url = get_direct_link(url, cookies)
    if not direct_url:
        # This is your error mapped to API
        raise HTTPException(403, "DiskWala returned metadata but no public media URL. Share is app-only or requires authorization. Pass diskwala_cookies or make link public.")

    # Re-use your existing uploader job system
    task_id = uploader.create_job(direct_url, chat_id) # you already have JOBS dict
    background_tasks.add_task(uploader.process_job, task_id)
    return {"task_id": task_id, "status": "started"}

@app.post("/api/upload")
async def telegram_to_diskwala(data: dict, x_api_key: str = Header(None)):
    if x_api_key != API_KEY:
        raise HTTPException(401, "Invalid API Key")
    # 1. Download from Telegram using file_id / message link via core_client.bot
    # 2. Upload to DiskWala using their upload API
    # 3. return {"diskwala_url": new_url}
    return {"error": "You need to implement DiskWala upload API here"}

@app.get("/api/status/{task_id}")
async def status(task_id: str):
    job = uploader.JOBS.get(task_id)
    if not job: raise HTTPException(404, "Task not found")
    return job
