import machine
import os
import time
import struct
import gc
import network
import socket
import framebuf
import sdcard

# HARDWARE PINS & SETTINGS

lcd_cs  = machine.Pin(9,  machine.Pin.OUT, value=1)
lcd_dc  = machine.Pin(8,  machine.Pin.OUT, value=1)
lcd_rst = machine.Pin(15, machine.Pin.OUT, value=1)
lcd_bl  = machine.Pin(13, machine.Pin.OUT, value=1)
tp_cs   = machine.Pin(16, machine.Pin.OUT, value=1)
tp_irq  = machine.Pin(17, machine.Pin.IN, machine.Pin.PULL_UP) # Active LOW on touch
sd_cs   = machine.Pin(22, machine.Pin.OUT, value=1)

SCREEN_W   = 320
SCREEN_H   = 240
CHUNK_ROWS = 40
OVERLAY_Y  = 176
OVERLAY_H  = 64
TARGET_FPS = 4 # This sets the animation framerate, or at least the maximum framerate
FRAME_MS   = 1000 // TARGET_FPS # Framerate in milliseconds

# Big-endian RGB565 colours for ST7789
COL_BLACK  = 0x0000
COL_WHITE  = 0xFFFF
COL_CYAN   = 0xFF07 # 0x07FF byte-swapped
COL_YELLOW = 0xE0FF # 0xFFE0 byte-swapped
COL_ORANGE = 0x20FD # 0xFD20 byte-swapped

# MEMORY BUFFERS

gc.collect()
frame_buf        = bytearray(SCREEN_W * SCREEN_H * 2)
frame_mv_overlay = memoryview(frame_buf)[:OVERLAY_Y * SCREEN_W * 2]
chunk_buf        = bytearray(SCREEN_W * 3 * CHUNK_ROWS)
overlay_buf      = bytearray(SCREEN_W * OVERLAY_H * 2)
overlay_fb       = framebuf.FrameBuffer(overlay_buf, SCREEN_W, OVERLAY_H, framebuf.RGB565)

# Reusable scratch buffers for SPI commands and BMP headers
_cmd_buf = bytearray(1)
_win_buf = bytearray(4)
_hdr_buf = bytearray(54)

# SPI1 & ST7789 DISPLAY DRIVER

spi = machine.SPI(1, baudrate=1_000_000, polarity=0, phase=0,
                  sck=machine.Pin(10), mosi=machine.Pin(11), miso=machine.Pin(12))

def write_cmd(cmd, data=None):
    sd_cs.value(1)
    tp_cs.value(1)
    lcd_cs.value(0)
    lcd_dc.value(0)
    _cmd_buf[0] = cmd
    spi.write(_cmd_buf)
    if data:
        lcd_dc.value(1)
        spi.write(data)
    lcd_cs.value(1)

def init_display():
    lcd_rst.value(1); time.sleep_ms(50)
    lcd_rst.value(0); time.sleep_ms(50)
    lcd_rst.value(1); time.sleep_ms(150)

    write_cmd(0x11) # Sleep Out
    time.sleep_ms(120)
    write_cmd(0x36, b'\x60') # 320x240 Landscape
    write_cmd(0x3A, b'\x55') # 16-bit RGB565
    write_cmd(0x21)          # IPS Inversion ON
    write_cmd(0x29)          # Display ON
    time.sleep_ms(50)

def lcd_push_rows(buf, y0, y1):
    spi.init(baudrate=60_000_000)

    struct.pack_into(">HH", _win_buf, 0, 0, SCREEN_W - 1)
    write_cmd(0x2A, _win_buf)
    struct.pack_into(">HH", _win_buf, 0, y0, y1)
    write_cmd(0x2B, _win_buf)
    write_cmd(0x2C)

    lcd_dc.value(1)
    lcd_cs.value(0)
    spi.write(buf)
    lcd_cs.value(1)

    spi.init(baudrate=20_000_000)


# VIPER-ACCELERATED BMP CONVERTER

@micropython.viper
def convert_chunk_24_to_565(src: ptr8, dst: ptr8, rows: int, start_row: int):
    flip = 0
    if rows < 0:
        flip = 1
        rows = -rows

    si = 0
    for r in range(rows):
        file_row = start_row + r
        dst_row = (239 - file_row) if flip else file_row
        di = dst_row * 640 # 320 pixels * 2 bytes
        for _ in range(320):
            b   = src[si]
            g   = src[si + 1]
            red = src[si + 2]
            si += 3
            rgb565 = ((red & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3)
            dst[di]     = rgb565 >> 8
            dst[di + 1] = rgb565 & 0xFF
            di += 2

def render_bmp(filepath, show_overlay):
    lcd_cs.value(1)
    tp_cs.value(1)
    try:
        with open(filepath, "rb") as f:
            if f.readinto(_hdr_buf) != 54 or _hdr_buf[0] != 66 or _hdr_buf[1] != 77:
                return
            offset = struct.unpack_from("<I", _hdr_buf, 10)[0]
            w, h   = struct.unpack_from("<ii", _hdr_buf, 18)
            bpp    = struct.unpack_from("<H", _hdr_buf, 28)[0]
            if bpp != 24 or w != SCREEN_W or abs(h) != SCREEN_H:
                return

            rows_arg = -CHUNK_ROWS if h > 0 else CHUNK_ROWS
            f.seek(offset)

            for start_r in range(0, SCREEN_H, CHUNK_ROWS):
                f.readinto(chunk_buf)
                convert_chunk_24_to_565(chunk_buf, frame_buf, rows_arg, start_r)
    except OSError:
        return

    if show_overlay:
        lcd_push_rows(frame_mv_overlay, 0, OVERLAY_Y - 1)
    else:
        lcd_push_rows(frame_buf, 0, SCREEN_H - 1)

# SD CARD: WIFI.TXT, EXPRESSIONS & ANIMATIONS

expr_list          = []
anim_list          = []

active_expr        = "None"
active_expr_frames = []

playing_anim       = ""
current_frames     = []
frame_idx          = 0

device_ip          = ""
wifi_connected     = False

def load_wifi_txt():
    ssid, pwd = "", ""
    try:
        with open("/sd/wifi.txt", "r") as f:
            lines = [l.strip() for l in f if l.strip() and not l.strip().startswith("#")]
        plain = []
        for l in lines:
            upper = l.upper()
            if upper.startswith("SSID="):
                ssid = l.split("=", 1)[1].strip()
            elif upper.startswith("PASSWORD="):
                pwd = l.split("=", 1)[1].strip()
            else:
                plain.append(l)
        if not ssid and len(plain) >= 1: ssid = plain[0]
        if not pwd  and len(plain) >= 2: pwd  = plain[1]
    except OSError:
        pass
    return ssid, pwd

def list_subfolders(base_path):
    lcd_cs.value(1)
    folders = []
    try:
        for name in os.listdir(base_path):
            if name.startswith("."):
                continue
            if os.stat(base_path + "/" + name)[0] & 0x4000:
                folders.append(name)
        folders.sort()
    except OSError:
        pass
    return folders

def scan_all_folders():
    global expr_list, anim_list
    expr_list = list_subfolders("/sd/expressions")
    anim_list = list_subfolders("/sd/animations")

def get_bmp_files(folder_path):
    lcd_cs.value(1)
    frames = []
    try:
        for f in os.listdir(folder_path):
            if not f.startswith(".") and f.lower().endswith(".bmp"):
                frames.append(folder_path + "/" + f)
        frames.sort()
    except OSError:
        pass
    return frames

def set_expression(name):
    global active_expr, active_expr_frames, playing_anim, current_frames, frame_idx
    frames = get_bmp_files("/sd/expressions/" + name)
    if frames:
        active_expr        = name
        active_expr_frames = frames
        playing_anim       = ""
        current_frames     = active_expr_frames
        frame_idx          = 0

def trigger_animation(name):
    global playing_anim, current_frames, frame_idx
    frames = get_bmp_files("/sd/animations/" + name)
    if frames:
        playing_anim   = name
        current_frames = frames
        frame_idx      = 0

# TOUCH IP OVERLAY HUD

def draw_touch_overlay():
    overlay_fb.fill(COL_BLACK)
    overlay_fb.hline(0, 0, SCREEN_W, COL_CYAN)
    overlay_fb.hline(0, 1, SCREEN_W, COL_CYAN)

    if wifi_connected:
        overlay_fb.text("http://" + device_ip, 10, 16, COL_YELLOW) # Shows connected IP address
    else:
        overlay_fb.text("Wi-Fi Offline", 10, 16, COL_ORANGE)

    lcd_push_rows(overlay_buf, OVERLAY_Y, SCREEN_H - 1)

# HTTP WEB SERVER

def handle_http_client(srv):
    try:
        cl, _ = srv.accept()
    except OSError:
        return

    try:
        cl.settimeout(0.5)
        req = cl.recv(512).decode("utf-8", "ignore")

        redirect = False
        if "GET /expr?name=" in req:
            part = req.split("GET /expr?name=", 1)[1].split(" ", 1)[0]
            set_expression(part.replace("%20", " "))
            redirect = True
        elif "GET /anim?name=" in req:
            part = req.split("GET /anim?name=", 1)[1].split(" ", 1)[0]
            trigger_animation(part.replace("%20", " "))
            redirect = True
        elif "GET /rescan" in req:
            scan_all_folders()
            redirect = True

        if redirect:
            cl.sendall(b"HTTP/1.1 303 See Other\r\nLocation: /\r\nConnection: close\r\n\r\n")
        else:
            expr_links = "".join(f"<li><a href='/expr?name={e}'>{e}</a></li>" for e in expr_list)
            anim_links = "".join(f"<li><a href='/anim?name={a}'>{a}</a></li>" for a in anim_list)
            status = f"{active_expr} (Playing: {playing_anim})" if playing_anim else active_expr

            html = (
                "HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nConnection: close\r\n\r\n"
                f"<html><body><h1>Pico Player</h1>"
                f"<p>Expression: {status}</p>"
                f"<h3>Expressions (Loop)</h3><ul>{expr_links}</ul>"
                f"<h3>Animations (Play Once)</h3><ul>{anim_links}</ul>"
                f"<p><a href='/rescan'>Rescan SD</a></p>"
                "</body></html>"
            )
            cl.sendall(html.encode("utf-8"))
    except OSError:
        pass
    finally:
        cl.close()
        gc.collect()

# STARTUP & MAIN LOOP

sd = sdcard.SDCard(spi, sd_cs)
os.mount(os.VfsFat(sd), "/sd")
spi.init(baudrate=20_000_000)

init_display()
lcd_push_rows(frame_buf, 0, SCREEN_H - 1)

ssid, pwd = load_wifi_txt()
srv = None
if ssid:
    wlan = network.WLAN(network.STA_IF)
    wlan.active(True)
    wlan.connect(ssid, pwd)
    t0 = time.ticks_ms()
    while not wlan.isconnected() and time.ticks_diff(time.ticks_ms(), t0) < 15000:
        time.sleep_ms(250)
    if wlan.isconnected():
        wifi_connected = True
        device_ip = wlan.ifconfig()[0]
        srv = socket.socket()
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("0.0.0.0", 80))
        srv.listen(2)
        srv.setblocking(False)

scan_all_folders()
if expr_list:
    start_expr = next((e for e in expr_list if e.lower() == "idle"), expr_list[0])
    set_expression(start_expr)

overlay_end_ms = time.ticks_add(time.ticks_ms(), 4000)
last_touch_ms  = 0
last_frame_ms  = 0
draw_touch_overlay()

while True:
    if srv:
        handle_http_client(srv)

    now = time.ticks_ms()

    if tp_irq.value() == 0 and time.ticks_diff(now, last_touch_ms) > 300:
        last_touch_ms = now
        was_showing = time.ticks_diff(overlay_end_ms, now) > 0
        overlay_end_ms = time.ticks_add(now, 4000)
        if not was_showing:
            draw_touch_overlay()

    show_overlay = time.ticks_diff(overlay_end_ms, now) > 0

    if current_frames and time.ticks_diff(now, last_frame_ms) >= FRAME_MS:
        last_frame_ms = now
        render_bmp(current_frames[frame_idx], show_overlay)
        frame_idx += 1

        if frame_idx >= len(current_frames):
            if playing_anim:
                playing_anim   = ""
                current_frames = active_expr_frames
            frame_idx = 0