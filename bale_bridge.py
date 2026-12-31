"""
Bale Bridge - يستقبل تحديثات بله ويوجهها لمنطق الأعمال الموحد
"""
import os
import logging
from aiohttp import web
from baleropy import Bot as BaleBot, Dispatcher as BaleDispatcher, F
from baleropy.types import Message as BaleMessage, CallbackQuery as BaleCallback

logger = logging.getLogger("BaleBridge")
BALE_TOKEN = os.getenv("BALE_BOT_TOKEN", "").strip()

def create_bale_app(handle_message_func, handle_callback_func):
    """
    ينشئ تطبيق aiohttp يستقبل Webhook بله.
    handle_message_func: دالة موحدة تستقبل (user_id, text, platform) وتعيد الرد.
    handle_callback_func: دالة موحدة تستقبل (user_id, callback_data, platform) وتعيد الرد.
    """
    if not BALE_TOKEN:
        logger.warning("⚠️ BALE_BOT_TOKEN not set - Bale bridge disabled")
        return None

    bale_bot = BaleBot(BALE_TOKEN)
    dp = BaleDispatcher()

    @dp.message(F.text)
    async def on_bale_message(message: BaleMessage):
        user = message.from_user
        # استدعاء نفس منطق المعالجة الموحد
        reply_text, reply_markup = await handle_message_func(
            user_id=user.id,
            text=message.text,
            platform="bale",
            first_name=user.first_name or "",
            username=user.username or "",
        )
        if reply_text:
            await message.answer(reply_text, reply_markup=reply_markup)

    @dp.callback_query()
    async def on_bale_callback(callback: BaleCallback):
        user = callback.from_user
        reply_text, reply_markup = await handle_callback_func(
            user_id=user.id,
            callback_data=callback.data,
            platform="bale",
        )
        await callback.answer()
        if reply_text and callback.message:
            await callback.message.edit_text(reply_text, reply_markup=reply_markup)

    async def webhook_handler(request):
        """نقطة نهاية Webhook لبله"""
        try:
            data = await request.json()
            # baleropy يتوقع التحديث ككائن؛ نمرره لـ dp
            await dp.feed_update(bale_bot, data)
            return web.Response(text="ok")
        except Exception as e:
            logger.error("Bale webhook error: %s", e)
            return web.Response(status=500, text="error")

    app = web.Application()
    app.router.add_post(f"/bale/{BALE_TOKEN}", webhook_handler)
    return app, bale_bot