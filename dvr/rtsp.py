#!/usr/bin/env python3
# -*- coding: utf-8 -*-

from urllib.parse import quote


RTSP_PATTERNS = {
    "dahua": "/cam/realmonitor?channel={channel}&subtype=0",
    "cpplus": "/cam/realmonitor?channel={channel}&subtype=0",
    "hikvision": "/Streaming/Channels/{channel}01",
    "generic": "/cam/realmonitor?channel={channel}&subtype=0"
}


def rtsp_path(brand, channel):

    brand = brand.lower() if brand else "generic"

    pattern = RTSP_PATTERNS.get(brand, RTSP_PATTERNS["generic"])

    return pattern.format(channel=channel)


def build_rtsp_url(ip, port, user, pwd, brand, channel):

    user_enc = quote(user, safe="")
    pwd_enc = quote(pwd, safe="")

    path = rtsp_path(brand, channel)

    return f"rtsp://{user_enc}:{pwd_enc}@{ip}:{port}{path}"
