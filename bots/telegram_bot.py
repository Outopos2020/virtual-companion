#!/usr/bin/env python3
"""Telegram Bot - 社区方案B"""

import os, sys, asyncio, json, httpx
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from telegram import Update
from telegram.ext import Application, CommandHandler, MessageHandler, filters, ContextTypes

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
API_BASE  = os.getenv("API_BASE", "http://localhost:8000")

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "🤖 欢迎来到 AI 虚拟聊天伴侣！\n\n"
        "命令：\n"
        "/characters - 浏览可用角色\n"
        "/chat <角色ID> - 开始聊天\n"
        "/forum - 查看社区帖子\n"
        "/help - 帮助"
    )

async def characters(update: Update, context: ContextTypes.DEFAULT_TYPE):
    async with httpx.AsyncClient() as client:
        r = await client.get(f"{API_BASE}/api/characters")
        chars = r.json()
    if not chars:
        await update.message.reply_text("暂无可用角色。请在 Web 端创建。")
        return
    text = "✨ 可用角色：\n\n" + "\n".join(f"• {c['name']}（{c['source']}） ID: `{c['id'][:8]}`" for c in chars[:20])
    await update.message.reply_text(text, parse_mode="Markdown")

async def forum(update: Update, context: ContextTypes.DEFAULT_TYPE):
    async with httpx.AsyncClient() as client:
        r = await client.get(f"{API_BASE}/api/forum")
        posts = r.json()
    if not posts:
        await update.message.reply_text("暂无社区帖子。")
        return
    text = "👥 社区热帖：\n\n" + "\n".join(f"• [{p['category']}] {p['title'][:80]} ({p['reply_count']}回复)" for p in posts[:10])
    await update.message.reply_text(text)

async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """For future: route messages to active chat sessions"""
    await update.message.reply_text("请在 Web 端选择角色开始聊天。或使用 /characters 查看角色列表。")

def main():
    if not BOT_TOKEN:
        print("TELEGRAM_BOT_TOKEN not set. Bot disabled.")
        return
    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("characters", characters))
    app.add_handler(CommandHandler("forum", forum))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))
    print("🤖 Telegram Bot running...")
    app.run_polling()

if __name__ == "__main__":
    main()
