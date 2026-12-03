"""Browser control of the recorder's Android display."""
import asyncio
from io import BytesIO
import math
import os

import grpc
from google.protobuf.empty_pb2 import Empty
from PIL import Image
from starlette.applications import Starlette
from starlette.responses import FileResponse
from starlette.routing import Route, WebSocketRoute
from starlette.websockets import WebSocketDisconnect

import emulator_controller_pb2 as emu
from emulator_controller_pb2_grpc import EmulatorControllerStub


HOST = os.environ.get("BVG_REEL_ANDROID_HOST", "reel-android")
KEYS = {"Backspace", "Delete", "Enter", "Tab", "Escape", "ArrowLeft", "ArrowRight",
        "ArrowUp", "ArrowDown", "Home", "End", "GoBack", "GoHome"}


async def index(request):
    return FileResponse("index.html", headers={"Cache-Control": "no-cache"})


async def control(socket):
    await socket.accept()
    async with grpc.aio.insecure_channel(
        f"{HOST}:8554", options=[("grpc.max_receive_message_length", 32 * 1024 * 1024)]
    ) as channel:
        device = EmulatorControllerStub(channel)
        try:
            configs = await device.getDisplayConfigurations(Empty(), timeout=8)
            display = next(d for d in configs.displays if d.display == 0)
            async with asyncio.TaskGroup() as tasks:
                tasks.create_task(stream_display(socket, device))
                tasks.create_task(read_input(socket, device, display))
        except* (WebSocketDisconnect, OSError):
            pass
        except* grpc.RpcError:
            await socket.close(code=1013)
        except* (ValueError, KeyError, TypeError):
            await socket.close(code=1003)


async def stream_display(socket, device):
    request = emu.ImageFormat(format=emu.ImageFormat.RGB888, width=720, height=1900)
    previous = None
    while True:
        frame = await device.getScreenshot(request, timeout=5)
        if frame.image and frame.image != previous:
            output = BytesIO()
            size = frame.format.width, frame.format.height
            Image.frombytes("RGB", size, frame.image).save(output, "JPEG", quality=88)
            await socket.send_bytes(output.getvalue())
            previous = frame.image
        await asyncio.sleep(0.08)


async def read_input(socket, device, display):
    pressed = False
    x = y = 0
    try:
        while True:
            message = await socket.receive_json()
            kind = message["type"]
            if kind == "touch":
                x = coordinate(message["x"], display.width)
                y = coordinate(message["y"], display.height)
                pressed = message["down"] is True
                await touch(device, x, y, pressed)
            elif kind == "key" and message["key"] in KEYS:
                await device.sendKey(emu.KeyboardEvent(key=message["key"], eventType=emu.KeyboardEvent.keypress))
            elif kind == "selectAll":
                # The emulator's qwerty2 key layout omits Ctrl. Send Android's Ctrl+A action.
                await adb("push", "--sync", "select-all.jar", "/data/local/tmp/reel-select-all.jar")
                await adb("shell", "CLASSPATH=/data/local/tmp/reel-select-all.jar app_process / SelectAll")
            elif kind in {"text", "paste"}:
                value = message["text"]
                if not isinstance(value, str) or len(value) > 65536:
                    raise ValueError("Invalid text")
                if kind == "text" and len(value) < 128 and value.isascii():
                    await device.sendKey(emu.KeyboardEvent(text=value))
                elif value:
                    await device.setClipboard(emu.ClipData(text=value))
                    # Android's paste action inserts the clipboard at the current selection.
                    await adb("shell", "input", "keyevent", "279")
            else:
                raise ValueError("Unsupported input")
    finally:
        if pressed:
            await touch(device, x, y, False)


async def adb(*args):
    proc = await asyncio.create_subprocess_exec(
        "adb", "-H", HOST, "-s", "emulator-5554", *args,
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
    if await proc.wait():
        raise OSError("Android input failed")


def coordinate(value, pixels):
    if not isinstance(value, (int, float)) or not math.isfinite(value) or not 0 <= value <= 1:
        raise ValueError("Invalid touch position")
    return round(value * (pixels - 1))


async def touch(device, x, y, pressed):
    point = emu.Touch(x=x, y=y, pressure=1024 if pressed else 0)
    await device.sendTouch(emu.TouchEvent(touches=[point]))


app = Starlette(routes=[Route("/", index), WebSocketRoute("/control", control)])
