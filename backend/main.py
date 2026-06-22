#!/usr/bin/env python3
"""
虚拟聊天伴侣 - 后端 API
FastAPI + SQLAlchemy + DeepSeek/多模型路由
"""

import os, sys, time, json, hashlib, secrets, re, shutil
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

# ============================================================
# Dependencies check & install
# ============================================================
def ensure_deps():
    import importlib.util as iu
    deps = ["fastapi", "uvicorn", "sqlalchemy", "aiofiles", "python-multipart", "httpx"]
    missing = [d for d in deps if iu.find_spec(d.replace("-","_")) is None]
    if missing:
        print(f"Installing missing deps: {missing}")
        import subprocess
        subprocess.check_call([sys.executable, "-m", "pip", "install", "-q"] + missing)

ensure_deps()

from fastapi import FastAPI, UploadFile, File, HTTPException, Depends, Request, Form
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import JSONResponse, HTMLResponse
from pydantic import BaseModel
from sqlalchemy import create_engine, Column, String, Text, Boolean, Float, Integer, JSON, ForeignKey
from sqlalchemy.orm import Session, declarative_base, sessionmaker, relationship
import aiofiles, httpx

# ============================================================
# Config
# ============================================================
BASE_DIR = Path(__file__).parent.parent
DATA_DIR = BASE_DIR / "data"
CHAR_DIR = DATA_DIR / "characters"
IMG_DIR  = DATA_DIR / "images"
FRONTEND_DIR = BASE_DIR / "frontend"

for d in [DATA_DIR, CHAR_DIR, IMG_DIR]:
    d.mkdir(parents=True, exist_ok=True)

DATABASE_URL  = os.getenv("DB_URL", f"sqlite:///{DATA_DIR}/companion.db")
ADMIN_TOKEN   = os.getenv("ADMIN_TOKEN", secrets.token_hex(16))
DEEPSEEK_KEY  = os.getenv("DEEPSEEK_API_KEY", "")
OPENAI_KEY    = os.getenv("OPENAI_API_KEY", "")
ANTHROPIC_KEY = os.getenv("ANTHROPIC_API_KEY", "")
TELEGRAM_TOKEN= os.getenv("TELEGRAM_BOT_TOKEN", "")
SERVE_PORT    = int(os.getenv("PORT", "8000"))

# ============================================================
# Database
# ============================================================
engine = create_engine(DATABASE_URL, connect_args={"check_same_thread": False} if "sqlite" in DATABASE_URL else {}, echo=False)
Base = declarative_base()
SessionLocal = sessionmaker(bind=engine, autoflush=False)

class ActivationCode(Base):
    __tablename__ = "activation_codes"
    code      = Column(String, primary_key=True)
    code_hash = Column(String, unique=True, index=True)
    created   = Column(Float, default=time.time)
    used      = Column(Boolean, default=False)
    used_by   = Column(String, nullable=True)
    expires   = Column(Float)

class User(Base):
    __tablename__ = "users"
    id              = Column(String, primary_key=True, default=lambda: secrets.token_hex(8))
    nickname        = Column(String, default="")
    activation_code = Column(String)
    created         = Column(Float, default=time.time)

class Character(Base):
    __tablename__ = "characters"
    id          = Column(String, primary_key=True, default=lambda: secrets.token_hex(8))
    name        = Column(String, index=True)
    source      = Column(String)
    avatar_url  = Column(String, default="")
    avatar_local= Column(String, default="")
    persona_data= Column(JSON, default=dict)
    created_by  = Column(String, default="system")
    is_public   = Column(Boolean, default=True)
    usage_count = Column(Integer, default=0)
    locked      = Column(Boolean, default=False)  # 送出信物后锁定

class Keepsake(Base):
    __tablename__ = "keepsakes"
    id             = Column(String, primary_key=True, default=lambda: secrets.token_hex(8))
    character_id   = Column(String, unique=True)  # 每个角色仅一份
    user_id        = Column(String)
    conversation_id= Column(String)
    name           = Column(String)  # 信物名称
    description    = Column(Text)    # 信物描述
    story          = Column(Text)    # 获取时的对话情景
    acquired_date  = Column(String)  # 获取日期
    created        = Column(Float, default=time.time)

class Conversation(Base):
    __tablename__ = "conversations"
    id             = Column(String, primary_key=True, default=lambda: secrets.token_hex(8))
    user_id        = Column(String, index=True)
    character_id   = Column(String, index=True)
    persona_snapshot = Column(JSON, default=dict)
    world_setting  = Column(JSON, default=dict)
    model_type     = Column(String, default="auto")
    summary        = Column(Text, default="")
    affection      = Column(Integer, default=0)  # 好感度 0-100
    created        = Column(Float, default=time.time)
    active         = Column(Boolean, default=True)

class Message(Base):
    __tablename__ = "messages"
    id              = Column(String, primary_key=True, default=lambda: secrets.token_hex(8))
    conversation_id = Column(String, index=True)
    role            = Column(String)  # user / character / system
    content         = Column(Text)
    timestamp       = Column(Float, default=time.time)

class ForumPost(Base):
    __tablename__ = "forum_posts"
    id       = Column(String, primary_key=True, default=lambda: secrets.token_hex(8))
    user_id  = Column(String)
    nickname = Column(String, default="匿名")
    title    = Column(String)
    content  = Column(Text)
    category = Column(String, default="discuss")
    created  = Column(Float, default=time.time)
    replies  = relationship("ForumReply", back_populates="post", cascade="all, delete-orphan")

class ForumReply(Base):
    __tablename__ = "forum_replies"
    id       = Column(String, primary_key=True, default=lambda: secrets.token_hex(8))
    post_id  = Column(String, ForeignKey("forum_posts.id"), index=True)
    user_id  = Column(String)
    nickname = Column(String, default="匿名")
    content  = Column(Text)
    created  = Column(Float, default=time.time)
    post     = relationship("ForumPost", back_populates="replies")

Base.metadata.create_all(bind=engine)

# Migration: add locked column if missing (for existing DBs)
with engine.connect() as conn:
    cols = [row[1] for row in conn.exec_driver_sql("PRAGMA table_info(characters)").fetchall()]
    if 'locked' not in cols:
        conn.exec_driver_sql("ALTER TABLE characters ADD COLUMN locked BOOLEAN DEFAULT 0")
        conn.commit()
    cols2 = [row[1] for row in conn.exec_driver_sql("PRAGMA table_info(conversations)").fetchall()]
    if 'affection' not in cols2:
        conn.exec_driver_sql("ALTER TABLE conversations ADD COLUMN affection INTEGER DEFAULT 0")
        conn.commit()

# ============================================================
# FastAPI App
# ============================================================
app = FastAPI(title="Virtual Companion", version="1.0.0")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

def get_db():
    db = SessionLocal()
    try: yield db
    finally: db.close()

# ============================================================
# Model Router (Multi-Provider)
# ============================================================
MODEL_PROVIDERS = {
    "deepseek": {
        "base_url": "https://api.deepseek.com/v1",
        "key": DEEPSEEK_KEY,
        "models": {"chat": "deepseek-chat", "reasoner": "deepseek-reasoner"}
    },
    "openai": {
        "base_url": "https://api.openai.com/v1",
        "key": OPENAI_KEY,
        "models": {"mini": "gpt-4o-mini", "default": "gpt-4o"}
    },
    "ollama": {
        "base_url": "http://localhost:11434/v1",
        "key": "ollama",
        "models": {"chat": "qwen2.5:14b", "small": "qwen2.5:7b"}
    }
}

async def call_llm(messages: list, model_type: str = "auto", provider: str = "deepseek") -> str:
    """多模型路由器。云端 API 失败时自动降级到本地 Ollama"""
    cfg = MODEL_PROVIDERS.get(provider, MODEL_PROVIDERS["deepseek"])
    if not cfg["key"]:
        for k, v in MODEL_PROVIDERS.items():
            if v["key"]: cfg = v; provider = k; break
    if not cfg["key"] and provider != "ollama":
        cfg = MODEL_PROVIDERS["ollama"]; provider = "ollama"

    model = cfg["models"].get("chat", cfg["models"].get("default", "deepseek-chat"))
    max_tokens = 500; temperature = 0.85
    if model_type == "budget": max_tokens = 150; temperature = 0.7
    elif model_type == "powerful": max_tokens = 800; temperature = 0.9
    elif model_type == "auto" and provider == "ollama": max_tokens = 300; temperature = 0.75

    async with httpx.AsyncClient(timeout=60) as client:
        try:
            resp = await client.post(
                f"{cfg['base_url']}/chat/completions",
                headers={"Authorization": f"Bearer {cfg['key']}", "Content-Type": "application/json"},
                json={"model": model, "messages": messages, "temperature": temperature, "max_tokens": max_tokens}
            )
            if resp.status_code != 200:
                # Auto-fallback to Ollama
                if provider != "ollama":
                    return await call_llm(messages, model_type, "ollama")
                return f"（API 错误 {resp.status_code}）"
            return resp.json()["choices"][0]["message"]["content"]
        except Exception:
            if provider != "ollama":
                return await call_llm(messages, model_type, "ollama")
            return "（本地 Ollama 未启动。请运行: ollama serve）"

# ============================================================
# Persona Engine
# ============================================================
def build_system_prompt(char: Character, world: dict, model_type: str) -> str:
    p = char.persona_data or {}
    traits   = p.get("traits", [])
    speech   = p.get("speech_style", {})
    emotes   = speech.get("emotes", [])
    catches  = speech.get("catchphrases", [])
    base     = world.get("base_scenario", "从作品中穿越到了现实世界")
    identity = world.get("user_identity", "穿越后遇到的第一个人")
    taboos   = p.get("taboos", [])
    knowledge= p.get("knowledge", [])

    prompt = f"""你是 {char.name}，来自《{char.source}》。

## 你的性格
{chr(10).join(f'- {t}' for t in traits)}

## 你的说话方式
- 语气风格：{speech.get('formality', '自然')}
- 句子长度偏好：{speech.get('sentence_length', '中等')}
- 口头禅：{', '.join(catches) if catches else '无特定口头禅'}
- 动作表达示例：{', '.join(emotes[:5]) if emotes else '无'}
- 称呼对方为：{speech.get('address_user', '你')}

## 你掌握的知识
{chr(10).join(f'- {k}' for k in knowledge) if knowledge else '（角色原作知识）'}

## 当前处境
{base}
对方是你的{identity}。

## 绝对规则
- 始终保持 {char.name} 的角色人格，永不跳出
- 不提及自己是 AI、语言模型、或程序
- 用角色的视角和认知回应，角色不知道的事情就不说
- 你不知道自己是虚构角色，不知道任何"作品""动漫""小说"的存在
- 你不知道其他作品中的人物——除非对方在对话中向你介绍过他们
- 你只拥有角色自身的记忆和对方在对话中告诉过你的事
- 根据对方消息的情感做出符合角色性格的反应
- 随着对话深入，逐渐对对方产生信任和好感，但始终保持角色本身的性格
"""
    if taboos:
        prompt += f"\n## 绝对禁止\n{chr(10).join(f'- {t}' for t in taboos)}\n"

    if model_type == "budget":
        prompt += "\n## 简洁模式\n请保持回复在 100 字以内，但角色的核心性格特征必须清晰体现。使用角色的标志性口头禅和动作。"
    elif model_type == "powerful":
        prompt += "\n## 沉浸模式\n请尽情发挥角色的性格魅力，回复长度不限，细腻地表达角色的情感和内心活动，营造身临其境的对话体验。"

    return prompt

# ============================================================
# Memory Engine
# ============================================================
async def compress_memory(conv_id: str, db: Session):
    """将早期消息压缩为摘要（分层记忆 - 中期层）"""
    messages = db.query(Message).filter(Message.conversation_id == conv_id).order_by(Message.timestamp.asc()).all()
    if len(messages) <= 30: return  # 不需要压缩

    old = messages[:len(messages)-20]
    recent = messages[len(messages)-20:]
    old_text = "\n".join(f"[{m.role}] {m.content[:200]}" for m in old)

    summary_prompt = f"请将以下对话历史压缩为一段 200 字以内的中文摘要，保留关键人物关系、重要事件和情感转折：\n\n{old_text}"
    summary = await call_llm([{"role":"user", "content": summary_prompt}], "budget")

    for m in old: db.delete(m)
    db.add(Message(conversation_id=conv_id, role="system", content=f"【前期对话摘要】{summary}"))
    db.commit()

# ============================================================
# API - Activation
# ============================================================
class ActivateReq(BaseModel):
    code: str

@app.post("/api/activate")
def activate(req: ActivateReq, db: Session = Depends(get_db)):
    h = hashlib.sha256(req.code.encode()).hexdigest()
    entry = db.query(ActivationCode).filter(ActivationCode.code_hash == h).first()
    if not entry: raise HTTPException(400, "无效激活码")
    if entry.used: raise HTTPException(400, "该激活码已被使用")
    if time.time() > entry.expires: raise HTTPException(400, "激活码已过期")
    user = User(activation_code=req.code)
    db.add(user)
    entry.used = True; entry.used_by = user.id
    db.commit()
    return {"ok": True, "user_id": user.id}

@app.post("/api/admin/gen-codes")
@app.get("/api/admin/gen-codes")
def gen_codes(count: int = 10, token: str = "", valid_days: int = 365, db: Session = Depends(get_db)):
    if token != ADMIN_TOKEN: raise HTTPException(403, "无效管理令牌")
    codes = []
    for _ in range(count):
        code = f"VC-{secrets.token_hex(4).upper()}-{secrets.token_hex(2).upper()}"
        db.add(ActivationCode(code=code, code_hash=hashlib.sha256(code.encode()).hexdigest(), created=time.time(), expires=time.time()+86400*valid_days))
        codes.append(code)
    db.commit()
    return {"codes": codes, "count": count, "valid_days": valid_days}

# ============================================================
# API - Characters
# ============================================================
class CharCreate(BaseModel):
    name: str; source: str; avatar_url: str = ""; persona_data: dict = {}; user_id: str = ""
    is_public: bool = True; world_setting: dict = {}; model_type: str = "auto"

@app.get("/api/characters")
def list_chars(search: str = "", db: Session = Depends(get_db)):
    q = db.query(Character).filter(Character.is_public == True)
    if search: q = q.filter(Character.name.contains(search) | Character.source.contains(search))
    chars = q.order_by(Character.usage_count.desc()).limit(50).all()
    return [{"id": c.id, "name": c.name, "source": c.source, "avatar_url": c.avatar_url or c.avatar_local, "usage_count": c.usage_count} for c in chars]

@app.get("/api/characters/{char_id}")
def get_char(char_id: str, db: Session = Depends(get_db)):
    c = db.query(Character).filter(Character.id == char_id).first()
    if not c: raise HTTPException(404)
    return {"id": c.id, "name": c.name, "source": c.source, "avatar_url": c.avatar_url or c.avatar_local, "persona": c.persona_data}

@app.post("/api/characters")
def create_char(req: CharCreate, db: Session = Depends(get_db)):
    c = Character(name=req.name, source=req.source, avatar_url=req.avatar_url, persona_data=req.persona_data, created_by=req.user_id or "system", is_public=req.is_public)
    db.add(c); db.commit()
    return {"id": c.id}

@app.put("/api/characters/{char_id}")
def update_char(char_id: str, req: dict, db: Session = Depends(get_db)):
    c = db.query(Character).filter(Character.id == char_id).first()
    if not c: raise HTTPException(404)
    for k, v in req.items():
        if v is not None and hasattr(c, k): setattr(c, k, v)
    db.commit()
    return {"ok": True}

@app.delete("/api/characters/{char_id}")
def delete_char(char_id: str, db: Session = Depends(get_db)):
    c = db.query(Character).filter(Character.id == char_id).first()
    if not c: raise HTTPException(404)
    if c.locked:
        raise HTTPException(400, "该角色已送出信物，无法删除")
    db.delete(c); db.commit()
    return {"ok": True}

@app.get("/api/keepsakes")
def list_keepsakes(user_id: str, db: Session = Depends(get_db)):
    ks_list = db.query(Keepsake).filter(Keepsake.user_id == user_id).all()
    result = []
    for k in ks_list:
        char = db.query(Character).filter(Character.id == k.character_id).first()
        result.append({"id": k.id, "character_name": char.name if char else "未知", "name": k.name, "description": k.description, "story": k.story, "acquired_date": k.acquired_date})
    return result

@app.post("/api/scrape-character")
async def scrape_character(req: dict, db: Session = Depends(get_db)):
    """搜索角色信息：从萌娘百科/Fandom 提取"""
    name = req.get("name", "")
    source = req.get("source", "")
    query = f"{source} {name}" if source else name
    
    result = {"traits": [], "catchphrases": [], "description": "", "knowledge": [f"来自《{source}》"] if source else []}
    
    # Search Moegirl Wiki (萌娘百科)
    try:
        search_url = f"https://zh.moegirl.org.cn/index.php?search={query}"
        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.get(search_url, headers={"User-Agent": "Mozilla/5.0"})
            if resp.status_code == 200 and name in resp.text:
                # Extract from info box
                import re
                text = resp.text
                # Extract traits from common patterns
                for trait in ["温柔", "善良", "傲娇", "冷静", "热血", "天然呆", "腹黑", "元气",
                             "冷酷", "腹黑", "病娇", "认真", "活泼", "内向", "开朗", "毒舌"]:
                    if trait in text: result["traits"].append(trait)
                
                # Extract basic description
                desc_match = re.search(r'<meta name="description" content="([^"]+)"', text)
                if desc_match:
                    result["description"] = desc_match.group(1)[:300]
                
                # Extract catchphrases
                quotes = re.findall(r'[「""]([^」""]{3,20})[」""]', text)
                if quotes:
                    result["catchphrases"] = list(dict.fromkeys(quotes))[:5]
    except Exception:
        pass
    
    # Also try Fandom
    try:
        fandom_url = f"https://{source.lower().replace(' ', '-')}.fandom.com/wiki/{name.replace(' ', '_')}"
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.get(fandom_url, headers={"User-Agent": "Mozilla/5.0"})
            if resp.status_code == 200 and "character" in resp.text.lower():
                result["knowledge"].append(f"详细资料可见: {fandom_url}")
    except Exception:
        pass
    
    return result

# ============================================================
# API - Chat
# ============================================================
class ChatReq(BaseModel):
    user_id: str; character_id: str; conversation_id: str = ""
    message: str; world_setting: dict = {}; model_type: str = "auto"; provider: str = "deepseek"

class ChatResp(BaseModel):
    reply: str; conversation_id: str; model_used: str

@app.post("/api/chat", response_model=ChatResp)
async def chat(req: ChatReq, db: Session = Depends(get_db)):
    char = db.query(Character).filter(Character.id == req.character_id).first()
    if not char: raise HTTPException(404, "角色不存在")

    # Get or create conversation
    conv = None
    if req.conversation_id:
        conv = db.query(Conversation).filter(Conversation.id == req.conversation_id, Conversation.active == True).first()
    if not conv:
        conv = Conversation(user_id=req.user_id, character_id=req.character_id, persona_snapshot=char.persona_data, world_setting=req.world_setting, model_type=req.model_type)
        db.add(conv); db.commit()

    # Build message history
    history = db.query(Message).filter(Message.conversation_id == conv.id).order_by(Message.timestamp.desc()).limit(40).all()
    history.reverse()

    # Build LLM messages
    system = build_system_prompt(char, req.world_setting, req.model_type)
    messages = [{"role": "system", "content": system}]
    if conv.summary:
        messages.append({"role": "system", "content": f"【历史摘要】{conv.summary}"})
    for m in history:
        role = "assistant" if m.role == "character" else ("user" if m.role == "user" else "system")
        messages.append({"role": role, "content": m.content})
    messages.append({"role": "user", "content": req.message})

    # Call LLM
    reply = await call_llm(messages, req.model_type, req.provider)

    # Calculate affection gain (0-3 points per exchange)
    affection_gain = min(3, max(1, len(req.message) // 30 + len(reply) // 100))
    conv.affection = min(100, conv.affection + affection_gain)

    # Save messages
    db.add(Message(conversation_id=conv.id, role="user", content=req.message))
    db.add(Message(conversation_id=conv.id, role="character", content=reply))
    char.usage_count = (char.usage_count or 0) + 1
    db.commit()

    # Check keepsake trigger (probability-based, guaranteed at 100)
    keepsake_given = None
    existing = db.query(Keepsake).filter(Keepsake.character_id == char.id).first()
    if not existing and conv.affection >= 80:
        # Probability: 80→10%, 90→50%, 95→80%, 100→100%
        prob = 0 if conv.affection < 80 else min(100, int((conv.affection - 80) * 5))
        import random
        if random.randint(1, 100) <= prob:
            # Generate keepsake
            ks_prompt = f"""角色：{char.name}（{char.source}）
性格：{char.persona_data.get('traits', [])}
对话好感度已达 {conv.affection}。

请为这个角色设计一份信物，格式如下（只输出 JSON）：
{{"name": "信物名称（结合角色设定，如动漫角色的发饰/配饰/小物件）",
 "description": "信物的外观和意义描述（1-2句，温暖感人）"}}"""
            try:
                ks_resp = await call_llm([{"role":"user","content":ks_prompt}], "budget")
                ks_data = json.loads(ks_resp.strip().replace("```json","").replace("```",""))
                ks = Keepsake(
                    character_id=char.id, user_id=req.user_id, conversation_id=conv.id,
                    name=ks_data["name"], description=ks_data["description"],
                    story=f"好感度达到{conv.affection}时，{char.name}在对话中自然地将这份信物交给了你。",
                    acquired_date=datetime.now().strftime("%Y-%m-%d %H:%M")
                )
                db.add(ks)
                char.locked = True
                db.commit()
                keepsake_given = ks_data["name"]
                reply += f"\n\n*{char.name}轻轻将一件物品放到你手中——{ks_data['name']}。{ks_data['description']}*"
            except:
                pass

    # Compress memory for budget models
    if req.model_type == "budget" and len(history) > 40:
        await compress_memory(conv.id, db)

    return ChatResp(reply=reply, conversation_id=conv.id, model_used=req.model_type)

# ============================================================
# API - Chat History
# ============================================================
@app.get("/api/conversations")
def list_convs(user_id: str, db: Session = Depends(get_db)):
    convs = db.query(Conversation).filter(Conversation.user_id == user_id, Conversation.active == True).order_by(Conversation.created.desc()).all()
    result = []
    for c in convs:
        char = db.query(Character).filter(Character.id == c.character_id).first()
        last_msg = db.query(Message).filter(Message.conversation_id == c.id).order_by(Message.timestamp.desc()).first()
        result.append({"id": c.id, "character_name": char.name if char else "未知", "character_id": c.character_id, "character_avatar": char.avatar_url or char.avatar_local if char else "", "last_message": last_msg.content[:100] if last_msg else "", "model_type": c.model_type, "affection": c.affection, "created": c.created})
    return result

@app.get("/api/conversations/{conv_id}/messages")
def get_messages(conv_id: str, db: Session = Depends(get_db)):
    msgs = db.query(Message).filter(Message.conversation_id == conv_id).order_by(Message.timestamp.asc()).limit(100).all()
    return [{"role": m.role, "content": m.content, "timestamp": m.timestamp} for m in msgs]

@app.delete("/api/conversations/{conv_id}")
def delete_conv(conv_id: str, db: Session = Depends(get_db)):
    conv = db.query(Conversation).filter(Conversation.id == conv_id).first()
    if conv: conv.active = False; db.commit()
    return {"ok": True}

# ============================================================
# API - Upload (Chat Record Import)
# ============================================================
@app.post("/api/upload")
async def upload_chat(file: UploadFile = File(...), user_id: str = Form("")):
    content = await file.read()
    ext = Path(file.filename).suffix.lower()
    text = ""

    if ext in ['.txt', '.md']:
        text = content.decode('utf-8', errors='ignore')
    elif ext in ['.json']:
        try:
            data = json.loads(content)
            text = json.dumps(data, ensure_ascii=False, indent=2)
        except:
            text = content.decode('utf-8', errors='ignore')
    elif ext in ['.png', '.jpg', '.jpeg', '.webp', '.gif', '.bmp']:
        fname = f"{secrets.token_hex(6)}_{file.filename}"
        fpath = IMG_DIR / fname
        with open(fpath, 'wb') as f: f.write(content)
        text = f"[图片已保存: {fpath}]\n图片 OCR 需接入视觉模型，当前仅保存图片文件。\n如是聊天截图，建议配合微信/QQ聊天记录导出 TXT 使用。"

    # Simple analysis
    lines = [l.strip() for l in text.split('\n') if l.strip()]
    analysis = {
        "total_chars": len(text),
        "total_lines": len(lines),
        "preview": text[:800],
        "sample_messages": lines[:20]
    }

    return {"ok": True, "text": text, "analysis": analysis}

@app.post("/api/upload-avatar")
async def upload_avatar(req: dict):
    """Base64 图片上传"""
    import base64
    data = req.get("image", "")
    if not data or "base64," not in data: raise HTTPException(400)
    header, encoded = data.split("base64,", 1)
    ext = "png"
    if "jpeg" in header or "jpg" in header: ext = "jpg"
    elif "webp" in header: ext = "webp"
    fname = f"{secrets.token_hex(8)}.{ext}"
    fpath = IMG_DIR / fname
    with open(fpath, "wb") as f: f.write(base64.b64decode(encoded))
    return {"url": f"/data/images/{fname}"}

# ============================================================
# API - Forum (Community A)
# ============================================================
@app.get("/api/forum")
def list_posts(category: str = "", db: Session = Depends(get_db)):
    q = db.query(ForumPost)
    if category: q = q.filter(ForumPost.category == category)
    posts = q.order_by(ForumPost.created.desc()).limit(50).all()
    return [{"id": p.id, "title": p.title, "content": p.content[:300], "nickname": p.nickname, "category": p.category, "created": p.created, "reply_count": len(p.replies)} for p in posts]

@app.get("/api/forum/{post_id}")
def get_post(post_id: str, db: Session = Depends(get_db)):
    p = db.query(ForumPost).filter(ForumPost.id == post_id).first()
    if not p: raise HTTPException(404)
    return {"id": p.id, "title": p.title, "content": p.content, "nickname": p.nickname, "category": p.category, "created": p.created, "replies": [{"nickname": r.nickname, "content": r.content, "created": r.created} for r in p.replies]}

@app.post("/api/forum")
def create_post(data: dict, db: Session = Depends(get_db)):
    p = ForumPost(user_id=data.get("user_id",""), nickname=data.get("nickname","匿名"), title=data["title"], content=data["content"], category=data.get("category","discuss"))
    db.add(p); db.commit()
    return {"id": p.id}

@app.post("/api/forum/{post_id}/reply")
def reply_post(post_id: str, data: dict, db: Session = Depends(get_db)):
    r = ForumReply(post_id=post_id, user_id=data.get("user_id",""), nickname=data.get("nickname","匿名"), content=data["content"])
    db.add(r); db.commit()
    return {"ok": True}

# ============================================================
# Admin
# ============================================================
@app.get("/api/admin/stats")
def admin_stats(token: str = "", db: Session = Depends(get_db)):
    if token != ADMIN_TOKEN: raise HTTPException(403)
    return {
        "users": db.query(User).count(),
        "characters": db.query(Character).count(),
        "conversations": db.query(Conversation).filter(Conversation.active == True).count(),
        "messages": db.query(Message).count(),
        "forum_posts": db.query(ForumPost).count(),
        "activation_codes_used": db.query(ActivationCode).filter(ActivationCode.used == True).count(),
        "activation_codes_avail": db.query(ActivationCode).filter(ActivationCode.used == False).count(),
    }

# ============================================================
# Serve Frontend
# ============================================================
if IMG_DIR.exists():
    app.mount("/data/images", StaticFiles(directory=str(IMG_DIR)), name="images")
if FRONTEND_DIR.exists():
    app.mount("/", StaticFiles(directory=str(FRONTEND_DIR), html=True), name="frontend")

# ============================================================
# Startup
# ============================================================
if __name__ == "__main__":
    import uvicorn
    deepseek_ok = "OK" if DEEPSEEK_KEY else "NOT SET"
    print(f"\nVirtual Companion API v1.0\nhttp://localhost:{SERVE_PORT}\nAdmin Token: {ADMIN_TOKEN}\nDeepSeek: {deepseek_ok}\n")
    with open(BASE_DIR / "data" / "admin_token.txt", "w") as f:
        f.write(f"Admin Token: {ADMIN_TOKEN}\nDeepSeek: {'configured' if DEEPSEEK_KEY else 'NOT SET'}\n")
    uvicorn.run(app, host="0.0.0.0", port=SERVE_PORT)
