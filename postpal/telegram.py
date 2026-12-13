"""The Telegram Bot API calls Postpal needs. Same approach as Himma's bot, but for many chats."""
import json
import urllib.error
import urllib.request
import uuid
from pathlib import Path


class Telegram:
    def __init__(self, token, opener=urllib.request.urlopen):
        self.base = f"https://api.telegram.org/bot{token}/"
        self.files = f"https://api.telegram.org/file/bot{token}/"
        self.opener = opener

    def _send(self, req, method, timeout=60):
        try:
            with self.opener(req, timeout=timeout) as reply:
                data = json.loads(reply.read())
        except urllib.error.HTTPError as e:
            data = json.loads(e.read() or b"{}")
        if not data.get("ok"):
            raise RuntimeError(f"Telegram {method}: {data.get('description')}")
        return data["result"]

    def call(self, method, _seconds=60, **params):
        req = urllib.request.Request(self.base + method, data=json.dumps(params).encode(),
                                     headers={"Content-Type": "application/json"}, method="POST")
        return self._send(req, method, _seconds)

    def get_updates(self, offset, wait=0):
        """wait > 0 keeps the request open until a message arrives (long polling)."""
        return self.call("getUpdates", wait + 30, offset=offset, timeout=wait,
                         allowed_updates=["message", "callback_query"])

    @staticmethod
    def _keyboard(buttons):
        return {"inline_keyboard": [[{"text": t, "callback_data": d} for t, d in row] for row in buttons]}

    def send_text(self, chat_id, text, buttons=None):
        params = {"chat_id": chat_id, "text": text[:4000], "disable_web_page_preview": True}
        if buttons:
            params["reply_markup"] = self._keyboard(buttons)
        return self.call("sendMessage", **params).get("message_id")

    def send_photo(self, chat_id, path, caption="", buttons=None):
        fields = {"chat_id": chat_id, "caption": caption[:1000]}
        if buttons:
            fields["reply_markup"] = json.dumps(self._keyboard(buttons))
        boundary = uuid.uuid4().hex
        parts = [f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
                 for k, v in fields.items()]
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="photo"; filename="{Path(path).name}"\r\n'
                     f"Content-Type: image/jpeg\r\n\r\n".encode() + Path(path).read_bytes() + b"\r\n")
        body = b"".join(parts) + f"--{boundary}--\r\n".encode()
        req = urllib.request.Request(self.base + "sendPhoto", data=body, method="POST",
                                     headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
        return self._send(req, "sendPhoto", 120).get("message_id")

    def remove_buttons(self, chat_id, message_id):
        try:
            self.call("editMessageReplyMarkup", chat_id=chat_id, message_id=message_id,
                      reply_markup={"inline_keyboard": []})
        except RuntimeError:
            pass  # the message is too old or already has no buttons

    def typing(self, chat_id):
        try:
            self.call("sendChatAction", chat_id=chat_id, action="typing")
        except RuntimeError:
            pass

    def answer_callback(self, callback_id, text=""):
        try:
            self.call("answerCallbackQuery", callback_query_id=callback_id, text=text)
        except RuntimeError:
            pass

    def download(self, file_id, out):
        """Saves a photo the owner sent. Telegram gives a path first, then the file."""
        path = self.call("getFile", file_id=file_id)["file_path"]
        with self.opener(urllib.request.Request(self.files + path), timeout=120) as reply:
            Path(out).parent.mkdir(parents=True, exist_ok=True)
            Path(out).write_bytes(reply.read())
        return out
