#!/usr/bin/env python3
"""Weather Agent: Open-Meteo -> Groq LLM -> table-based Gmail briefing.

Setup:  pip install requests
Secrets (env variables, or the app asks you):
        GROQ_API_KEY, GMAIL_ADDRESS, GMAIL_APP_PASSWORD (16-char App Password)
"""
import getpass
import json
import os
import smtplib
import time
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import formataddr
from html import escape

import requests

# ---------------- SETTINGS (edit here) ----------------
LATITUDE = 11.0018
LONGITUDE = 76.9947
PLACE_NAME = "Coimbatore, Tamil Nadu, India"
RECEIVERS = ""          # "a@gmail.com, b@gmail.com" (blank = ask)
SEND_TIME = "07:00"     # 24-hour HH:MM or HH:MM:SS
PREPARE_SECONDS = 60    # fetch data this early, send exactly on time
IST = timezone(timedelta(hours=5, minutes=30), "IST")
PREFERRED_MODELS = ["openai/gpt-oss-120b", "openai/gpt-oss-20b", "qwen/qwen3.8-27b"]
GROQ_URL = "https://api.groq.com/openai/v1"

WMO = {0: "Clear sky", 1: "Mainly clear", 2: "Partly cloudy", 3: "Overcast", 45: "Fog",
       48: "Rime fog", 51: "Light drizzle", 53: "Drizzle", 55: "Dense drizzle",
       56: "Freezing drizzle", 57: "Freezing drizzle", 61: "Light rain", 63: "Rain",
       65: "Heavy rain", 66: "Freezing rain", 67: "Freezing rain", 71: "Light snow",
       73: "Snow", 75: "Heavy snow", 77: "Snow grains", 80: "Light showers",
       81: "Showers", 82: "Violent showers", 85: "Snow showers", 86: "Snow showers",
       95: "Thunderstorm", 96: "Thunderstorm with hail", 99: "Thunderstorm with hail"}
GUIDE_KEYS = [("summary", "Summary"), ("umbrella", "Umbrella"), ("car", "Car"),
              ("bike", "Bike"), ("recommended_mode", "Recommended mode"),
              ("clothing", "Clothing"), ("health", "Health"),
              ("best_time", "Best time to go out")]
CONFIG = {}


def now():
    return datetime.now(IST)


def log(text):
    print(f"[{now():%H:%M:%S}] {text}")


def secret(name, prompt, hidden=True):
    if name not in CONFIG:
        value = os.getenv(name) or (getpass.getpass if hidden else input)(prompt + ": ")
        if not value.strip():
            raise ValueError(f"{name} is required")
        CONFIG[name] = value.strip()
    return CONFIG[name]


def get_json(url, params):
    for attempt in range(1, 4):
        try:
            response = requests.get(url, params=params, timeout=15)
            response.raise_for_status()
            return response.json()
        except requests.RequestException:
            if attempt == 3:
                raise
            time.sleep(2)


# ---------------- WEATHER ----------------
def show(value, unit=""):
    return "N/A" if value is None else f"{value}{unit}"


def aqi_label(aqi):
    if aqi is None:
        return "N/A"
    for limit, label in [(50, "Good"), (100, "Moderate"), (150, "Unhealthy for sensitive"),
                         (200, "Unhealthy"), (300, "Very unhealthy")]:
        if aqi <= limit:
            return label
    return "Hazardous"


def fetch_weather():
    base = {"latitude": LATITUDE, "longitude": LONGITUDE, "timezone": "Asia/Kolkata"}
    data = get_json("https://api.open-meteo.com/v1/forecast", {
        **base, "forecast_days": 2,
        "current": "weather_code,temperature_2m,apparent_temperature,relative_humidity_2m,"
                   "precipitation,cloud_cover,wind_speed_10m,wind_direction_10m,"
                   "wind_gusts_10m,surface_pressure",
        "hourly": "weather_code,temperature_2m,precipitation_probability,precipitation,"
                  "wind_speed_10m,visibility",
        "daily": "weather_code,temperature_2m_max,temperature_2m_min,"
                 "precipitation_probability_max,precipitation_sum,uv_index_max,"
                 "wind_speed_10m_max,sunrise,sunset"})
    try:
        air = get_json("https://air-quality-api.open-meteo.com/v1/air-quality",
                       {**base, "current": "us_aqi,pm2_5,pm10"})["current"]
    except (requests.RequestException, KeyError):
        air = {}

    cur, hour = data["current"], data["hourly"]
    day = {key: values[0] for key, values in data["daily"].items()}
    compass = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]
    direction = compass[round(cur["wind_direction_10m"] / 45) % 8]
    aqi = air.get("us_aqi")

    current = [
        ("Condition", WMO.get(cur["weather_code"], "Unknown")),
        ("Temperature", f"{cur['temperature_2m']} C (feels like {cur['apparent_temperature']} C)"),
        ("Humidity", show(cur["relative_humidity_2m"], " %")),
        ("Rain now", show(cur["precipitation"], " mm")),
        ("Cloud cover", show(cur["cloud_cover"], " %")),
        ("Wind", f"{cur['wind_speed_10m']} km/h {direction}, gusts {cur['wind_gusts_10m']} km/h"),
        ("Pressure", show(round(cur["surface_pressure"]), " hPa")),
        ("Air quality", f"US AQI {show(aqi)} ({aqi_label(aqi)}), "
                        f"PM2.5 {show(air.get('pm2_5'))}, PM10 {show(air.get('pm10'))}")]
    today = [
        ("Outlook", WMO.get(day["weather_code"], "Unknown")),
        ("High / Low", f"{day['temperature_2m_max']} C / {day['temperature_2m_min']} C"),
        ("Rain chance (max) / total", f"{show(day['precipitation_probability_max'], ' %')} / "
                                      f"{show(day['precipitation_sum'], ' mm')}"),
        ("UV index (max)", show(day["uv_index_max"])),
        ("Max wind", show(day["wind_speed_10m_max"], " km/h")),
        ("Sunrise / Sunset", f"{day['sunrise'][-5:]} / {day['sunset'][-5:]}")]

    start = cur["time"][:13] + ":00"
    first = hour["time"].index(start)
    hours = []
    for i in range(first, min(first + 12, len(hour["time"]))):
        visibility = hour["visibility"][i]
        hours.append([
            hour["time"][i][-5:], WMO.get(hour["weather_code"][i], "Unknown"),
            show(hour["temperature_2m"][i], " C"),
            show(hour["precipitation_probability"][i], " %"),
            show(hour["precipitation"][i], " mm"),
            show(hour["wind_speed_10m"][i], " km/h"),
            "N/A" if visibility is None else f"{visibility / 1000:.1f} km"])
    return {"observed": cur["time"].replace("T", " "), "current": current,
            "today": today, "hours": hours}


# ---------------- GROQ LLM ----------------
def groq_headers():
    return {"Authorization": "Bearer " + secret("GROQ_API_KEY", "Groq API key")}


def ask_model(model, prompt, max_tokens):
    body = {"model": model, "temperature": 0.2, "max_completion_tokens": max_tokens,
            "messages": [{"role": "user", "content": prompt}],
            "response_format": {"type": "json_object"}}
    if "gpt-oss" in model:
        body["reasoning_effort"] = "low"
    response = requests.post(f"{GROQ_URL}/chat/completions", headers=groq_headers(),
                             json=body, timeout=20)
    response.raise_for_status()
    return json.loads(response.json()["choices"][0]["message"]["content"])


def candidate_models():
    response = requests.get(f"{GROQ_URL}/models", headers=groq_headers(), timeout=15)
    response.raise_for_status()
    listed = {m["id"] for m in response.json()["data"] if m.get("active", True)}
    return [m for m in PREFERRED_MODELS if m in listed]


def check_models():
    log("Testing Groq models...")
    for model in candidate_models():
        try:
            ask_model(model, 'Reply with JSON: {"ok": true}', 500)
            print(f"  WORKING  {model}")
        except Exception as error:
            print(f"  FAILED   {model}  ({error})")


def rule_based(weather):
    chances = [int(r[3].split()[0]) for r in weather["hours"] if r[3] != "N/A"]
    wet = max(chances, default=0) >= 40
    return {"summary": "Automatic guidance (AI model unavailable).",
            "umbrella": "Carry an umbrella." if wet else "Rain is unlikely in the next 12 hours.",
            "car": "Drive with care on wet roads." if wet else "Suitable.",
            "bike": "Carry rain gear." if wet else "Suitable; wear a helmet.",
            "recommended_mode": "Car" if wet else "Car or bike",
            "clothing": "Comfortable clothing suited to the temperature.",
            "health": "Stay hydrated.", "best_time": "Check the hourly table.",
            "precautions": ["Stay hydrated", "Check tyre pressure before travel"]}


def get_guidance(weather):
    keys = ", ".join(k for k, _ in GUIDE_KEYS)
    prompt = ("You are a travel and weather advisor. Use ONLY the data below. No emojis, "
              "concise professional English. Reply as JSON with string keys "
              f"{keys}, and key precautions (array of exactly 5 short strings).\n"
              f"Location: {PLACE_NAME}\nData: {json.dumps(weather)}")
    try:
        for model in candidate_models():
            try:
                result = ask_model(model, prompt, 2000)
                if all(result.get(k) for k, _ in GUIDE_KEYS) and \
                        isinstance(result.get("precautions"), list):
                    log(f"Guidance generated by {model}")
                    return result, model
                log(f"{model} returned incomplete data, trying next")
            except (requests.RequestException, ValueError, KeyError) as error:
                log(f"{model} failed: {error}")
    except requests.RequestException as error:
        log(f"Groq unavailable: {error}")
    return rule_based(weather), "built-in rules"


# ---------------- MAIL TEMPLATE ----------------
CELL = "border:1px solid #d9dde1;padding:6px 8px;vertical-align:top;"
SHADE = "background:#f4f5f6;font-weight:bold;"


def table(title, rows, header=None, label_width="30%"):
    out = (f'<h3 style="font-size:12px;color:#4a5560;margin:18px 0 6px;">{title}</h3>'
           '<table width="100%" cellspacing="0" style="border-collapse:collapse;font-size:12px;">')
    if header:
        out += "<tr>" + "".join(f'<th align="left" style="{CELL}{SHADE}">{h}</th>'
                                for h in header) + "</tr>"
    for row in rows:
        out += "<tr>"
        for i, value in enumerate(row):
            style = CELL
            if i == 0 and not header:
                style += SHADE + f"width:{label_width};"
            out += f'<td style="{style}">{escape(str(value))}</td>'
        out += "</tr>"
    return out + "</table>"


def build_html(weather, guide, model):
    precautions = [(i, text) for i, text in enumerate(guide["precautions"][:5], 1)]
    return (
        '<div style="max-width:640px;margin:auto;padding:12px;background:#ffffff;'
        'color:#2f3640;font-family:Arial,Helvetica,sans-serif;">'
        '<h2 style="font-size:18px;margin:0 0 4px;">Weather Briefing</h2>'
        f'<div style="font-size:12px;color:#66707a;">{escape(PLACE_NAME)} '
        f'({LATITUDE}, {LONGITUDE})<br>Observed {weather["observed"]} | '
        f'Generated {now():%Y-%m-%d %H:%M:%S} IST</div>'
        + table("CURRENT CONDITIONS", weather["current"])
        + table("TODAY", weather["today"])
        + table("NEXT 12 HOURS", weather["hours"],
                ["Time", "Condition", "Temp", "Rain chance", "Rain", "Wind", "Visibility"])
        + table("TRAVEL GUIDANCE", [(label, guide[key]) for key, label in GUIDE_KEYS])
        + table("PRECAUTIONS", precautions, label_width="8%")
        + '<p style="font-size:11px;color:#7a838c;">Data source: Open-Meteo. '
          f'Guidance generated by {escape(model)}. This is an automated message.</p></div>')


def prepare():
    log("Fetching weather from Open-Meteo...")
    weather = fetch_weather()
    log("Requesting guidance from Groq...")
    guide, model = get_guidance(weather)
    return build_html(weather, guide, model)


# ---------------- MAIL ----------------
def mail_details():
    global RECEIVERS
    sender = secret("GMAIL_ADDRESS", "Your Gmail address", hidden=False)
    password = secret("GMAIL_APP_PASSWORD", "Gmail App Password").replace(" ", "")
    while not RECEIVERS.strip():
        RECEIVERS = input("Receiver email(s), comma separated: ")
    return sender, password, [r.strip() for r in RECEIVERS.split(",") if r.strip()]


def send_mail(html):
    sender, password, receivers = mail_details()
    message = EmailMessage()
    message["Subject"] = f"Weather Briefing | {PLACE_NAME} | {now():%d %b %Y, %H:%M}"
    message["From"] = formataddr(("Weather Agent", sender))
    # Several receivers are kept hidden from each other (Bcc)
    message["To"] = receivers[0] if len(receivers) == 1 else sender
    message.set_content("Please view this weather briefing in an HTML mail client.")
    message.add_alternative(html, subtype="html")
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30) as smtp:
        smtp.login(sender, password)
        smtp.send_message(message, to_addrs=receivers)
    log(f"Mail sent to {len(receivers)} receiver(s)")


# ---------------- SCHEDULER ----------------
def next_run(text):
    parts = [int(p) for p in text.split(":")]
    if len(parts) not in (2, 3):
        raise ValueError("Use HH:MM or HH:MM:SS")
    hh, mm, ss = (parts + [0])[:3]
    target = now().replace(hour=hh, minute=mm, second=ss, microsecond=0)
    return target if target > now() else target + timedelta(days=1)


def wait_until(target, label):
    while (left := (target - now()).total_seconds()) > 0:
        h, rest = divmod(int(left), 3600)
        print(f"\r{label} in {h:02}:{rest // 60:02}:{rest % 60:02}   ", end="", flush=True)
        time.sleep(min(left, 1.0 if left > 2 else 0.05))
    print()


def schedule():
    global SEND_TIME
    mail_details()      # collect secrets now, not at send time
    groq_headers()
    entered = input(f"Daily send time [{SEND_TIME}]: ").strip() or SEND_TIME
    target = next_run(entered)
    SEND_TIME = entered
    print("Keep this window open and the computer awake. Ctrl+C returns to menu.")
    while True:
        log(f"Next mail: {target:%d %b %Y %H:%M:%S} IST")
        try:
            wait_until(target - timedelta(seconds=PREPARE_SECONDS), "Preparing")
            html = None
            try:
                html = prepare()
            except Exception as error:
                log(f"Preparation failed, will retry at send time: {error}")
            wait_until(target, "Sending")
            for attempt in range(1, 4):
                try:
                    send_mail(html or prepare())
                    break
                except Exception as error:
                    log(f"Attempt {attempt}/3 failed: {error}")
                    time.sleep(10)
        except KeyboardInterrupt:
            print("\nSchedule stopped.")
            return
        target += timedelta(days=1)
        while target <= now():
            target += timedelta(days=1)


# ---------------- CONSOLE MENU ----------------
def preview():
    html = prepare()
    with open("preview.html", "w", encoding="utf-8") as file:
        file.write('<meta charset="utf-8">' + html)
    log("Saved preview.html - open it in your browser")


def main():
    actions = {"1": preview, "2": lambda: send_mail(prepare()),
               "3": schedule, "4": check_models}
    while True:
        print(f"\n=== WEATHER AGENT ===\n{PLACE_NAME} ({LATITUDE}, {LONGITUDE})\n"
              "1. Preview briefing\n2. Send mail now\n3. Schedule daily mail\n"
              "4. Check Groq models\n0. Exit")
        try:
            choice = input("Choose: ").strip()
            if choice == "0":
                break
            if choice in actions:
                actions[choice]()
            else:
                print("Enter 0 to 4.")
        except (KeyboardInterrupt, EOFError):
            break
        except smtplib.SMTPAuthenticationError:
            CONFIG.pop("GMAIL_APP_PASSWORD", None)
            log("Gmail login failed. Use an App Password, not your normal password.")
        except Exception as error:
            log(f"Error: {error}")
            if "401" in str(error):
                CONFIG.pop("GROQ_API_KEY", None)
    print("\nGoodbye.")


if __name__ == "__main__":
    main()
