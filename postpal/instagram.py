"""Publishing through Instagram's official Graph API (Instagram account linked to a Facebook Page)."""
import json
import time
import urllib.error
import urllib.parse
import urllib.request

GRAPH = "https://graph.facebook.com/v23.0"


class PublishUncertain(RuntimeError):
    """The final publish call failed, but Instagram may have published the post anyway."""


class Instagram:
    def __init__(self, token, user_id, opener=urllib.request.urlopen, sleep=time.sleep, graph=GRAPH):
        self.token, self.user_id, self.opener, self.sleep, self.graph = token, user_id, opener, sleep, graph

    def _call(self, path, method="GET", **params):
        params["access_token"] = self.token
        url = f"{self.graph}/{path}"
        if method == "GET":
            req = urllib.request.Request(url + "?" + urllib.parse.urlencode(params))
        else:
            req = urllib.request.Request(url, data=urllib.parse.urlencode(params).encode(), method="POST")
        try:
            with self.opener(req, timeout=60) as reply:
                data = json.loads(reply.read())
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"Instagram: {e.read().decode(errors='replace')[:300]}") from None
        if isinstance(data, dict) and "error" in data:
            raise RuntimeError(f"Instagram: {data['error'].get('message')}")
        return data

    def _container(self, **params):
        return self._call(f"{self.user_id}/media", "POST", **params)["id"]

    def _wait(self, container, seconds=120):
        for _ in range(seconds // 5):
            status = self._call(container, fields="status_code,status")
            if status.get("status_code") == "FINISHED":
                return
            if status.get("status_code") in ("ERROR", "EXPIRED"):
                raise RuntimeError(f"Instagram rejected the picture: {status.get('status')}")
            self.sleep(5)
        raise RuntimeError("Instagram took too long to prepare the pictures")

    def _publish(self, container):
        self._wait(container)
        try:
            return self._call(f"{self.user_id}/media_publish", "POST", creation_id=container)["id"]
        except Exception as e:  # Instagram may have published anyway: never retry by itself
            raise PublishUncertain(str(e)) from None

    def publish_feed(self, urls: list, caption: str) -> str:
        """Single picture or carousel (2-10). Returns the post's link."""
        if len(urls) == 1:
            container = self._container(image_url=urls[0], caption=caption)
        else:
            children = [self._container(image_url=u, is_carousel_item="true") for u in urls]
            for child in children:
                self._wait(child)
            container = self._container(media_type="CAROUSEL", children=",".join(children), caption=caption)
        media = self._publish(container)
        try:  # the post is up; failing to fetch its link must not count as a failure
            return self._call(media, fields="permalink").get("permalink", "")
        except Exception:  # noqa: BLE001
            return ""

    def publish_feed_videos(self, urls: list, caption: str) -> str:
        """Pictures turned into still videos with sound: a carousel of videos, or a Reel if there is one."""
        if len(urls) == 1:
            container = self._container(media_type="REELS", video_url=urls[0], caption=caption, share_to_feed="true")
        else:
            children = [self._container(media_type="VIDEO", video_url=u, is_carousel_item="true") for u in urls]
            for child in children:
                self._wait(child, seconds=600)
            container = self._container(media_type="CAROUSEL", children=",".join(children), caption=caption)
        self._wait(container, seconds=600)
        media = self._publish(container)
        try:
            return self._call(media, fields="permalink").get("permalink", "")
        except Exception:  # noqa: BLE001
            return ""

    def publish_story(self, url: str) -> str:
        return self._publish(self._container(image_url=url, media_type="STORIES"))
