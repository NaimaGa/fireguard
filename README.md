# FireGuard AI

> FireGuard AI is an extra layer of warning. It does not replace certified smoke detectors, fire alarms or the fire service. A camera cannot see a fire that is hidden, behind a wall, or in complete darkness before flames appear.

> FireGuard AI waa lakab digniin oo dheeri ah. Ma beddeli karo qalabka qiiqa lagu ogaado ee la aqoonsan yahay, alaarmiga dabka ama dab-damiska. Kaamiradu ma arki karto dab qarsoon, dab derbi ka dambeeya, ama goob gebi ahaanba mugdi ah ka hor inta aan ololku muuqan.

[Af-Soomaali](#af-soomaali) | [English](#english)

---

# Af-Soomaali

FireGuard AI wuxuu kaamirad ku raadiyaa qiiq iyo dab, wuu digaa, AI agent-na wuu baaraa dhacdada.

1. **Indhaha:** model-ka YOLO ayaa sawirka ka raadiya qiiq iyo dab.
2. **Falcelinta:** engine-ka ayaa go'aamiya heerka, shida siren-ka, oo dira Telegram. Internet iyo AI uma baahna.
3. **Maskaxda:** agent-ku (Claude) wuu eegaa sawirrada, wuu soo sheegaa, su'aalahana wuu ka jawaabaa. Digniin ma dhimi karo.

## Rakibidda Windows

Waxaad u baahan tahay Python 3.11 ama ka cusub (64-bit).

```powershell
winget install -e --id Python.Python.3.12
```

Terminal-ka xir oo mid cusub fur. Folder-ka `fireguard` gudihiisa mid mid u qor:

```powershell
py -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python scripts/get_weights.py
.venv\Scripts\python run.py
```

## Rakibidda Linux

```bash
sudo apt install python3-venv alsa-utils
python3 -m venv .venv
.venv/bin/pip install torch torchvision --index-url https://download.pytorch.org/whl/cpu
.venv/bin/pip install -r requirements.txt
.venv/bin/python scripts/get_weights.py
.venv/bin/python run.py
```

Haddii webcam-ku furmi waayo: `sudo usermod -aG video $USER`, kadib ka bax oo dib u gal. Amarrada hoose ee Windows, Linux ku beddel `.venv/bin/python`.

## Markii ugu horreysay

1. `run.py` wuxuu sameeyaa fayl `.env` ah oo password ku jiro. Fur oo eeg `FIREGUARD_PASSWORD`.
2. Browser-ka ku fur http://127.0.0.1:8000. Bogga hore ayaa soo baxaya: **Gal dashboard-ka** riix.
3. Riix **Shid codka digniinta** mar kasta oo aad bogga furto.
4. **Ku dar kaamirad.** Isha: `0` waa webcam-ka. Kaamirad IP: `rtsp://magac:password@192.168.1.20:554/stream`.
5. Dejinta, qaybta **Guud**: qor magaca goobta. Midabka mugdiga ah ama iftiinka, iyo luqadda, waxaa laga beddelaa bidhaamaha sare.
6. `Ctrl+K` wuxuu furaa raadinta: kaamirado, dhacdooyin iyo dejin.

### Faylka .env

Sadar kasta waa inuu magaca ku bilaabmaa. Faylkan cidna ha u dirin.

| Sadarka | Macnaha |
|---|---|
| `FIREGUARD_PASSWORD=` | Password-ka dashboard-ka, ugu yaraan 8 xaraf |
| `TELEGRAM_BOT_TOKEN=` | Token-ka @BotFather. Madhan = Telegram la'aan |
| `ANTHROPIC_API_KEY=` | Key-ga Claude (https://platform.claude.com). Madhan = agent la'aan |
| `LLM_MODEL=` | Default: `claude-haiku-5-5` |
| `AGENT_RUNS_PER_HOUR=` | Ugu badnaan inta jeer ee agent-ku shaqeeyo saacaddii. Default: 60 |
| `FIREGUARD_HOST=` | `127.0.0.1` = kombiyuutarkan keliya. `0.0.0.0` = telefoonka Wi-Fi-ga sidoo kale |
| `FIREGUARD_IMAGE_SIZE=` | `640`. `416` waa ka dhaqso badan yahay 3–4 kaamiradood, laakiin dabka yar wuu seegi karaa |

Kadib marka aad `.env` beddesho, `run.py` jooji (Ctrl+C) oo dib u bilow.

### Telegram

1. **@BotFather** u dir `/newbot`, token-ka `.env` geli, `run.py` dib u bilow.
2. Qof kasta ha furo bot-ka oo ha riixo **Start**.
3. **Dejinta**: riix **Ku dar** magaca, kadib **Dir digniin tijaabo ah**.

### Online (bilaash)

Dashboard-ka meel kasta ka fur, link https ah. Baaritaanka iyo siren-ku laptop-ka ayay ku sii socdaan.

```powershell
winget install --id Cloudflare.cloudflared
.venv\Scripts\python run.py --online
```

- Terminal cusub fur kadib marka aad cloudflared rakibto. Link-ga wuxuu ka soo baxayaa `ONLINE:`.
- `FIREGUARD_PASSWORD` waa inuu ugu yaraan 12 xaraf yahay. Qof kasta oo link-ga iyo password-ka haysta **kaamiradaha wuu arki karaa**.
- Link-gu mar kasta waa cusub yahay, wuuna dhacaa marka aad Ctrl+C riixdo. Laptop-ku waa inuu shidnaadaa.
- Xogtu waxay dhex martaa Cloudflare. Adeeggan bilaashka ah lama dammaanad qaado: digniinta Telegram iyo siren-ka ku tiirsanow.

## Heerarka

| Heerka | Goorta | Waxa dhacaya |
|---|---|---|
| Caadi | Wax lama arko | Cagaar |
| Feejignaan | 30% sawirrada, 3 s | Huruud, sawirro ayaa la kaydiyaa |
| Digniin Hore | Qiiq 60% / 5 s, ama dab 50% / 3 s | Cod gaaban, Telegram qofka koowaad, 60 s kadib kan xiga |
| DAB | Dab 70% / 5 s, qiiq iyo dab, qiiq 20 s, ama koritaan 50% | Siren, Telegram dhammaan, xusuusin 60 s kasta |

Digniin Hore iyo DAB keligood ma demaan. Qof waa inuu riixaa **Waan arkay**, kaamiraduna 15 s wax ma arkin.

## Tijaabada

Isticmaal muuqaal la duubay. **Dab ha shidin.**

```powershell
.venv\Scripts\python scripts/get_test_videos.py
.venv\Scripts\python run.py --demo videos/fire/town_hall_fire.webm
.venv\Scripts\python scripts/evaluate.py --fire videos/fire --nonfire videos/nonfire
.venv\Scripts\python scripts/agent_scenarios.py
.venv\Scripts\python -m pytest
```

Fariimaha Telegram ee demo-ga waxay ku bilaabmaan "TIJAABO KELIYA".

## Haddii dhib jiro

| Dhibka | Xalka |
|---|---|
| `py` lama garanayo | Terminal cusub fur, ama Python rakib |
| Model ma jiro | `scripts/get_weights.py` socodsii |
| Telegram weli lama dejin | `.env` hubi in magaca `TELEGRAM_BOT_TOKEN=` uu ku jiro, dib u bilow |
| Kaamiradu ma shaqaynayso | Barnaamij kale (Zoom, Camera) ma isticmaalayaa webcam-ka? |
| Kaamiradu wax ma aragto | Sawirku waa madow, waa la daboolay, **ama qiiq cufan ayaa jira**. Goobta hubi |
| AGENT-KU MA SHAQAYNAYO | Internet-ka, key-ga iyo lacagta hubi. Siren-ka iyo digniinuhu way socdaan |

## Muhiim

- Haddii kombiyuutarku damo, hurdo galo, ama korontadu go'do, **cidna lama digayo**. Windows: Settings, System, Power, ka dhig inuusan hurdin.
- Hal kombiyuutar oo ka dhow kaamirada iyo siren maqal leh ha jiro.
- Aag la iska indho tiray: dabka gudihiisa lama ogaan doono.
- Sawirrada dhacdada, ama kuwa aad weydiiso agent-ka, waxaa loo diraa Anthropic. **Dejinta** ayaad ka dami kartaa.
- Xogtu waxay ku jirtaa `data/`. 30 maalmood kadib waa la tirtiraa.

---

# English

FireGuard AI watches cameras for smoke and fire, warns people, and has an AI agent investigate.

1. **Eyes:** a YOLO model looks for smoke and fire in the pictures.
2. **Reflex:** plain code sets the level, sounds the siren and sends Telegram alerts. It needs no internet for the siren and no AI model.
3. **Brain:** the agent (Claude) looks at the pictures, reports, follows up and answers questions. It cannot lower an alert.

## Setup on Windows

You need Python 3.11 or newer (64-bit).

```powershell
winget install -e --id Python.Python.3.12
```

Close the terminal and open a new one. In the `fireguard` folder, one line at a time:

```powershell
py -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python scripts/get_weights.py
.venv\Scripts\python run.py
```

## Setup on Linux

```bash
sudo apt install python3-venv alsa-utils
python3 -m venv .venv
.venv/bin/pip install torch torchvision --index-url https://download.pytorch.org/whl/cpu
.venv/bin/pip install -r requirements.txt
.venv/bin/python scripts/get_weights.py
.venv/bin/python run.py
```

If the webcam does not open: `sudo usermod -aG video $USER`, then log out and in. For the Windows commands below, use `.venv/bin/python` on Linux.

## First start

1. `run.py` creates `.env` with a random password. Open the file and look at `FIREGUARD_PASSWORD`.
2. Open http://127.0.0.1:8000. The public front page appears: press **Open the dashboard** and log in.
3. Press **Enable alarm sound** each time you open the page. Browsers block sound until then.
4. **Add camera.** Source: `0` is the webcam. IP camera: `rtsp://user:password@192.168.1.20:554/stream`.
5. Settings, **General**: write the name of your site. The buttons at the top change the theme (dark or light) and the language.
6. `Ctrl+K` opens the search: cameras, events and settings.

### The .env file

Every line must start with its name. Never share this file. Real environment variables with the same name win over it.

| Line | Meaning |
|---|---|
| `FIREGUARD_PASSWORD=` | Dashboard password, at least 8 characters |
| `TELEGRAM_BOT_TOKEN=` | Token from @BotFather. Empty = no Telegram |
| `ANTHROPIC_API_KEY=` | Claude key (https://platform.claude.com). Empty = no agent |
| `LLM_MODEL=` | Default: `claude-haiku-5-5` |
| `AGENT_RUNS_PER_HOUR=` | The most agent runs in one hour, to limit the cost. Default: 60 |
| `FIREGUARD_HOST=` | `127.0.0.1` = this computer only. `0.0.0.0` = phones on the same Wi-Fi too. The connection is not encrypted: only on a network that you trust |
| `FIREGUARD_PORT=` | Default: 8000 |
| `FIREGUARD_IMAGE_SIZE=` | `640`. `416` is faster for 3 or 4 cameras but can miss small fires |

Restart `run.py` (Ctrl+C) after a change.

### Telegram

1. Send `/newbot` to **@BotFather**, put the token in `.env`, restart `run.py`.
2. Each person opens the bot and presses **Start**.
3. In **Settings** press **Add** next to the name, then **Send test alert**.

Only people on the list can use the bot. The acknowledge button is handled by code, not by the AI.

### Online (free)

Open the dashboard from anywhere through an https link. Detection and the siren stay on the laptop.

```powershell
winget install --id Cloudflare.cloudflared
.venv\Scripts\python run.py --online
```

- Open a new terminal after installing cloudflared. The link is printed after `ONLINE:`.
- `FIREGUARD_PASSWORD` must have at least 12 characters. Anybody with the link and the password **can see the cameras**.
- The link is new at each start and ends with Ctrl+C. The laptop must stay on.
- The pages pass through a Cloudflare Quick Tunnel, a free service without an uptime guarantee. Rely on the siren and Telegram for alerts.

### Online demo on a free server (Render)

It works while your computer is off. The `Dockerfile` starts the whole system on one recorded fire video, with a light copy of the model (`app/light_detector.py`), so that it fits in 512 MB. A server has no camera, so this is a demo, not protection.

1. Push the code to GitHub. On Render: New, Web Service, connect the repository, instance type Free.
2. Environment: `FIREGUARD_PASSWORD` (at least 12 characters, not the one of your real system), `TELEGRAM_BOT_TOKEN`, `ANTHROPIC_API_KEY`, and `FIREGUARD_DEMO_CONTACTS` as `Naima=your chat id`.
3. The video plays when somebody logs in. Reload the page to play it again.

A free server sleeps after 15 minutes without visitors and needs about a minute to wake up; the bot does not answer while it sleeps. Do not run it at the same time as another FireGuard with the same bot. Events and pictures are lost at every restart. Tested at a limit of 0.1 CPU and 512 MB: 200 MB used, about 1.6 pictures per second, ALARM about 12 seconds after the login.

## Levels

| Level | Default trigger | Action |
|---|---|---|
| Normal | Nothing persistent | Green |
| Watch | 30% of frames over 3 s | Yellow, snapshots are saved |
| Early warning | Smoke 60% over 5 s, or fire 50% over 3 s | Short beep, Telegram to the first contact, then the next after 60 s |
| Fire | Fire 70% over 5 s, smoke and fire together, smoke for 20 s, or 50% growth in 10 s | Siren, Telegram to everyone, reminder every 60 s |

Early warning and Fire never end by themselves. A person must acknowledge them, and the camera must be clear for 15 s. All values can be changed in Settings.

## The agent

It wakes when a level rises, a camera goes offline, a person writes, or a recheck is due. At most 8 tool calls and 30 seconds per run. It can look at frames and history, raise a level, send updates, ask a person, save notes, write reports and propose settings that a person must approve. There is no tool to lower a level, silence the siren, acknowledge, change settings or call the fire service. If it fails, the dashboard shows **AGENT OFFLINE – basic protection active** and everything else goes on.

## Testing

Use recorded video. **Do not light a fire.**

```powershell
.venv\Scripts\python scripts/get_test_videos.py
.venv\Scripts\python run.py --demo videos/fire/town_hall_fire.webm
.venv\Scripts\python scripts/evaluate.py --fire videos/fire --nonfire videos/nonfire
.venv\Scripts\python scripts/agent_scenarios.py
.venv\Scripts\python -m pytest
```

- `evaluate.py` reports the detection rate, the time to WARNING and false alarms per hour. Put a `visible.csv` (`file,visible_at`) next to the fire videos to measure the delay from the moment that smoke or flame is visible.
- `agent_scenarios.py` uses the real language model and costs a little money. Nothing goes to Telegram.
- Telegram messages from a demo start with "TEST ONLY".

## Measured results

28 December 2026. Windows 11 laptop, 8 GB RAM, no GPU, except where noted.

| Measurement | Result |
|---|---|
| WARNING on 2 videos of large fires (burning from the first second) | 2 of 2, after 3.0 s; ALARM after 5.0 s and 5.4 s |
| False alarms on a 2-minute steam video | 0 |
| Model speed | 10.4 frames per second in total, enough for 2 cameras at 5 FPS |
| Telegram delivery on the real network | 6 alerts, average 0.8 s, slowest 1.2 s (target 5 s) |
| Live webcam, a person in dark clothes close to the lens | **False smoke detections, several WATCH events.** The agent looked at the pictures, said that a person was the likely cause and asked the contact |
| 4 cameras for 5.5 minutes (cloud server, 2 CPU cores) | About 5 FPS each, memory steady at 690 MB |
| Agent with the real model (`claude-haiku-5-5`), first run, 4 scenarios | Good judgement, but it invented the phone number 999, once used an insulting Somali word, and once asked people to check during an ALARM. The first two are now blocked in code; the third is corrected in the prompt |
| Second run after the corrections: smoke, steam, sunset | None of these mistakes. Growing smoke: ALARM and "leave now". Steam: asked whether someone was cooking. Sunset: said that it was the sun and that it was not sure; the engine still gave a WARNING, as designed |
| Tokens of the second run | 187,123 sent, 10,868 received |
| Automatic tests | 235 passed (30 December 2026) |

3.0 s is the shortest possible time: the engine first needs a full 3 s of frames.

## Not tested, and known limits

- **Small or slowly growing real fires, night, fog, vehicle lights and red clothing were not measured.** The target "WARNING within 10 s of visible smoke" is not proven. Two fire videos are far too few to state a detection rate.
- The pretrained model reports a recall of 0.688 on its own test pictures: it misses about 3 in 10 smoke or fire objects in single pictures. It also takes other things for smoke or fire.
- False alarms per hour are not known. That needs hours of video from the real place.
- IP cameras (RTSP) were tested with a simulated stream, not with a real camera.
- Not tested on a real Linux desktop with a webcam and speakers, nor for days without a break.
- `train.py` was tested on a small artificial data set, not on the full D-Fire data set.
- The agent can be wrong about what it sees, and its Somali can contain mistakes. The scenarios "nobody replies" and "two cameras" were not repeated after the corrections.
- Read a proposed ignore zone carefully. In the sunset test the agent proposed a large one in the middle of the picture; a real fire there would not be detected.
- If the computer is off, asleep or without power, nobody is alerted. If the internet is down, Telegram messages wait.
- One computer, one site, at most 4 cameras, one shared password. HTTPS only with `--online`.
- `--online` was tested with a simulated tunnel program, not yet with a real Cloudflare address.
- A finished incident is closed when the program restarts. A fire that is still visible starts a new one.

## Future work

Several cooperating agents, a mobile app, user roles, payments, cloud hosting, temperature or gas sensors, automatic calls to the fire service, sprinkler control.

## Project

```
run.py                 start
app/engine.py          levels and timers, no other dependencies
app/detector.py        the only file that needs Ultralytics to run
app/camera.py          capture threads, reconnect, health checks
app/monitor.py         cameras + detector + engine
app/service.py         database, snapshots, settings
app/alerts.py          Telegram and its retry queue
app/sound.py           siren from the computer itself
app/main.py            web server, login, WebSocket
app/agent/             loop.py, tools.py, memory.py, llm.py, prompt.md
app/static/            dashboard, no build step and nothing loaded from the internet
  tokens.css           every color, text size and space, dark and light
  style.css            the dashboard; landing.css: the public front page
  js/                  core, live, agent, events, settings, search, landing, app
  i18n.json            all texts, Somali and English
  icons.svg, fonts/    local icons and fonts
scripts/               weights, videos, training, evaluation, scenarios
tests/
```

Optional training on D-Fire, on a computer with a GPU: see the top of `scripts/train.py`.

## License

- Ultralytics YOLO is under AGPL-3.0, and so are the pretrained weights (`rabahdev/fire-smoke-yolov8n`). **A closed-source commercial product needs an Ultralytics Enterprise License or a detector with a permissive license.** To replace the model, write another class with the same `detect(frame)` method as in `app/detector.py`.
- The weights were trained on D-Fire (`gaiasd/DFireDataset`). Some of its images keep the terms of their original sources; check them before commercial use.
- Fonts: Barlow and Barlow Condensed, SIL Open Font License (`app/static/fonts/OFL.txt`). Icons: Lucide, ISC (`app/static/icons-LICENSE.txt`).
- The files of the online demo: `deploy/CREDITS.txt`.
- The test videos come from Wikimedia Commons. Authors and licenses: `videos/CREDITS.txt`.
- `siren.wav` and `beep.wav` are generated by `scripts/make_sounds.py`.
