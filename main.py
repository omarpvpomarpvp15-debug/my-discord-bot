import discord
from discord.ext import commands
from google import genai
from google.genai import types
import os
import aiohttp
import io
import urllib.parse

import history as hist
from keep_alive import keep_alive

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
if not GEMINI_API_KEY:
    raise ValueError("لم يتم تعيين GEMINI_API_KEY في متغيرات البيئة")

client_ai = genai.Client(api_key=GEMINI_API_KEY)

SYSTEM_PROMPT = (
    "أنت مساعد ذكي ومفيد في سيرفر ديسكورد. "
    "أجب دائماً باللغة العربية بأسلوب واضح ومنظم. "
    "استخدم التنسيق الجيد مع النقاط والعناوين عند الحاجة. "
    "إذا سُئلت عن معلومة خارجية أو حدث حديث، استخدم البحث للحصول على أحدث المعلومات. "
    "إذا أُرسلت لك صورة، قم بتحليلها بدقة والإجابة على أي سؤال يتعلق بها. "
    "كن ودوداً وإيجابياً في ردودك."
)

VISION_SYSTEM_PROMPT = (
    "أنت مساعد ذكي متخصص في تحليل الصور. "
    "أجب دائماً باللغة العربية بأسلوب واضح ومنظم. "
    "قم بوصف الصورة وتحليل محتواها بدقة والإجابة على أي سؤال يتعلق بها. "
    "كن ودوداً وإيجابياً في ردودك."
)

IMAGE_KEYWORDS = ("ارسم", "image")
ALLOWED_CHANNEL_ID = 1488573237611991170
SUPPORTED_IMAGE_TYPES = {"image/jpeg", "image/png", "image/gif", "image/webp"}

conversation_data = hist.load_all()

intents = discord.Intents.default()
intents.message_content = True
intents.members = True

bot = commands.Bot(command_prefix="!", intents=intents)


def build_gemini_contents(messages: list) -> list:
    contents = []
    for msg in messages:
        role = "model" if msg["role"] == "model" else "user"
        contents.append(types.Content(role=role, parts=[types.Part(text=msg["text"])]))
    return contents


async def download_bytes(url: str) -> bytes | None:
    async with aiohttp.ClientSession() as session:
        async with session.get(url, timeout=aiohttp.ClientTimeout(total=60)) as resp:
            if resp.status == 200:
                return await resp.read()
    return None


async def generate_image(prompt: str) -> bytes | None:
    encoded = urllib.parse.quote(prompt)
    url = (
        f"https://image.pollinations.ai/prompt/{encoded}"
        f"?width=1024&height=1024&nologo=true&enhance=true"
    )
    return await download_bytes(url)


async def analyze_image_with_gemini(image_bytes: bytes, mime_type: str, user_text: str) -> str:
    question = user_text if user_text else "قم بوصف هذه الصورة وتحليل محتواها بالتفصيل."
    contents = [
        types.Part.from_bytes(data=image_bytes, mime_type=mime_type),
        types.Part(text=question),
    ]
    response = client_ai.models.generate_content(
        model="gemini-2.5-flash",
        contents=contents,
        config=types.GenerateContentConfig(
            system_instruction=VISION_SYSTEM_PROMPT,
            max_output_tokens=8192,
            temperature=0.5,
        ),
    )
    return response.text


@bot.event
async def on_ready():
    print(f"البوت يعمل الآن: {bot.user}")
    print(f"تم تحميل سجلات {len(conversation_data)} مستخدم من القرص")
    print("البوت متصل — Gemini AI + رؤية الصور + توليد الصور + حفظ السياق")


@bot.event
async def on_member_join(member):
    channel = bot.get_channel(ALLOWED_CHANNEL_ID)
    if channel:
        await channel.send(
            f"مرحباً {member.mention} في السيرفر! يسعدنا انضمامك معنا 🎉\n"
            "يمكنك التحدث معي بشكل طبيعي، أرفق صورة لتحليلها، أو اكتب **ارسم** لتوليد صورة!"
        )


@bot.event
async def on_message(message):
    if message.author == bot.user:
        return
    if message.author.bot:
        return

    await bot.process_commands(message)

    if message.content.startswith("!"):
        return
    if message.channel.id != ALLOWED_CHANNEL_ID:
        return

    content = message.content.strip()
    lower = content.lower()

    # ── ميزة الرسم ───────────────────────────────────────────────────────────
    for keyword in IMAGE_KEYWORDS:
        if lower.startswith(keyword):
            prompt = content[len(keyword):].strip()
            if not prompt:
                await message.reply(
                    "من فضلك اكتب وصف الصورة بعد الكلمة.\n"
                    "مثال: `ارسم غروب شمس على البحر`"
                )
                return

            async with message.channel.typing():
                try:
                    status_msg = await message.reply("جاري توليد الصورة، انتظر لحظة... 🎨")
                    image_bytes = await generate_image(prompt)
                    await status_msg.delete()
                    if image_bytes:
                        file = discord.File(io.BytesIO(image_bytes), filename="generated.png")
                        embed = discord.Embed(
                            title="🎨 الصورة المُولَّدة",
                            description=f"**الوصف:** {prompt}",
                            color=discord.Color.purple(),
                        )
                        embed.set_image(url="attachment://generated.png")
                        embed.set_footer(text="مدعوم بـ Pollinations AI")
                        await message.channel.send(file=file, embed=embed)
                    else:
                        await message.reply("عذراً، فشل توليد الصورة. حاول مرة أخرى.")
                except Exception as e:
                    print(f"خطأ في توليد الصورة: {e}")
                    await message.reply("عذراً، حدث خطأ أثناء توليد الصورة.")
            return

    # ── ميزة الرؤية ──────────────────────────────────────────────────────────
    image_attachments = [
        att for att in message.attachments
        if att.content_type and att.content_type.split(";")[0].strip() in SUPPORTED_IMAGE_TYPES
    ]

    if image_attachments:
        async with message.channel.typing():
            try:
                attachment = image_attachments[0]
                mime_type = attachment.content_type.split(";")[0].strip()
                image_bytes = await download_bytes(attachment.url)
                if not image_bytes:
                    await message.reply("عذراً، لم أتمكن من تنزيل الصورة.")
                    return

                reply = await analyze_image_with_gemini(image_bytes, mime_type, content)

                embed = discord.Embed(
                    title="🔍 تحليل الصورة",
                    description=reply[:4096] if len(reply) <= 4096 else reply[:4093] + "...",
                    color=discord.Color.green(),
                )
                embed.set_thumbnail(url=attachment.url)
                embed.set_footer(text="مدعوم بـ Google Gemini Vision")
                await message.reply(embed=embed)

            except Exception as e:
                print(f"خطأ في تحليل الصورة: {e}")
                await message.reply("عذراً، حدث خطأ أثناء تحليل الصورة.")
        return

    # ── المحادثة النصية مع حفظ السياق ────────────────────────────────────────
    if not content:
        return

    user_id = str(message.author.id)

    hist.append_message(conversation_data, user_id, "user", content)
    hist.save_all(conversation_data)

    contents = build_gemini_contents(hist.get_user_history(conversation_data, user_id))

    async with message.channel.typing():
        try:
            response = client_ai.models.generate_content(
                model="gemini-2.5-flash",
                contents=contents,
                config=types.GenerateContentConfig(
                    system_instruction=SYSTEM_PROMPT,
                    max_output_tokens=8192,
                    temperature=0.7,
                    tools=[types.Tool(google_search=types.GoogleSearch())],
                ),
            )

            reply = response.text

            hist.append_message(conversation_data, user_id, "model", reply)
            hist.save_all(conversation_data)

            if len(reply) > 2000:
                chunks = [reply[i:i+1990] for i in range(0, len(reply), 1990)]
                for chunk in chunks:
                    await message.reply(chunk)
            else:
                await message.reply(reply)

        except Exception as e:
            print(f"خطأ من Gemini: {e}")
            hist.clear_user(conversation_data, user_id)
            hist.save_all(conversation_data)
            await message.reply("عذراً، حدث خطأ أثناء معالجة طلبك. حاول مرة أخرى.")


@bot.command(name="مسح")
async def clear_history(ctx):
    user_id = str(ctx.author.id)
    hist.clear_user(conversation_data, user_id)
    hist.save_all(conversation_data)
    await ctx.send(f"{ctx.author.mention} تم مسح سجل محادثتك. يمكنك البدء من جديد!")


@bot.command(name="سياق")
async def show_context(ctx):
    user_id = str(ctx.author.id)
    messages = hist.get_user_history(conversation_data, user_id)
    if not messages:
        await ctx.send(f"{ctx.author.mention} لا يوجد سجل محادثة محفوظ لك حتى الآن.")
        return
    count = len(messages)
    await ctx.send(
        f"{ctx.author.mention} لديك **{count}** رسالة محفوظة في السياق "
        f"(الحد الأقصى {hist.MAX_MESSAGES_PER_USER})."
    )


@bot.command(name="مساعدة")
async def help_command(ctx):
    embed = discord.Embed(
        title="مساعدة البوت الذكي",
        description="أنا بوت ذكاء اصطناعي متكامل مدعوم بـ Gemini AI",
        color=discord.Color.blue(),
    )
    embed.add_field(
        name="💬 المحادثة الذكية",
        value="اكتب أي رسالة وسأرد بذكاء مع البحث في الإنترنت — **أتذكر سياق حوارنا كاملاً**",
        inline=False,
    )
    embed.add_field(
        name="🔍 تحليل الصور",
        value="أرفق أي صورة (مع سؤال اختياري) وسأقوم بتحليلها ووصفها بالتفصيل",
        inline=False,
    )
    embed.add_field(
        name="🎨 توليد الصور",
        value="اكتب **ارسم** أو **image** متبوعاً بالوصف\nمثال: `ارسم قطة تجلس على القمر`",
        inline=False,
    )
    embed.add_field(
        name="!مسح",
        value="مسح سجل محادثتك والبدء من جديد",
        inline=False,
    )
    embed.add_field(
        name="!سياق",
        value="عرض عدد الرسائل المحفوظة في ذاكرتك",
        inline=False,
    )
    embed.set_footer(text="مدعوم بـ Google Gemini AI + Pollinations AI")
    await ctx.send(embed=embed)


TOKEN = os.getenv("DISCORD_TOKEN")
if not TOKEN:
    raise ValueError("لم يتم تعيين DISCORD_TOKEN في متغيرات البيئة")

keep_alive()
bot.run(TOKEN)
