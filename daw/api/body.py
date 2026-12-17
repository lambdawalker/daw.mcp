"""Bound request bodies before decoding them."""

import json
import re

from fastapi import HTTPException, Request


async def bounded_body(request: Request, limit: int) -> bytearray:
    length = request.headers.get("content-length")
    if length is not None:
        if not re.fullmatch("[0-9]{1,18}", length):
            raise HTTPException(400, "Invalid content length")
        if int(length) > limit:
            raise HTTPException(413, "Request too large")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > limit:
            raise HTTPException(413, "Request too large")
        body.extend(chunk)
    return body


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate key")
        result[key] = value
    return result


def json_object(text: str) -> dict:
    value = json.loads(text, object_pairs_hook=unique_object)
    if not isinstance(value, dict):
        raise ValueError("Expected a JSON object")
    return value
