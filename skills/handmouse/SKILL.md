---
name: handmouse
description: "Hand Mouse: control the Windows cursor and games with webcam hand gestures (move, click, drag, right click, scroll, two-hand touch, game mode with re-bindable keys and per-game profiles), tune its speed and feel, and record custom hand poses bound to clicks or hotkeys."
---

# Hand Mouse

Webcam hand tracking (MediaPipe) that drives the real Windows cursor, keyboard and touch input in Ducky, UEFN, games and any app.

- `handmouse_status()`: setup progress (`setup_progress.steps`, percent, log), running, mode (`move`, `drag`, `scroll`, `touch`, `game`, `gesture`, `recording`, `paused`, `nohand`), matched custom gesture, `held` game keys, recent `events`, `last_record`, and speed: `fps` (camera frames a second), `ms` (frame arrival to input sent), `out_hz` (cursor updates a second).
- `handmouse_setup()`: one-time install (Python 3.9-3.12 venv + mediapipe + opencv, ~100 MB) in the background; poll `handmouse_status` for progress until `setup` is `ready`.
- `handmouse_start()` / `handmouse_stop()`: start or stop tracking. Start takes over the cursor: only on the person's request.
- `handmouse_settings()`: every setting as `fields[name] = {value, default, min, max, help}`. Read it before changing anything.
- `handmouse_save_settings(fields)`: change any of them, e.g. `{"smoothing": 0.7}`, `{"game_mode": true}`, `{"game_keys": {"pinch": "e", "look_pinch": "lmb"}}`, `{"builtins": {"scroll": false}}`. Invalid keys keep the old value.
- `handmouse_profile(action, name, fields?)`: per-game control presets. `save` stores the current game keys and feel under `name` (plus `fields` overrides), `apply` switches to them, `list`, `delete`.
- `handmouse_cameras(refresh?)`, `handmouse_reset_phone_camera()`: pick or fix the camera.
- `handmouse_gestures()`: custom gestures (no samples).
- `handmouse_record_gesture(name, action, seconds?, gesture_id?)`: record a static hand pose from the webcam (starts tracking if needed; 3 s countdown then `seconds` of capture). `gesture_id` re-records. Actions: `{type: click|double_click|right_click|middle_click|scroll|keys|pause|none, keys: "ctrl+tab", amount: 3, hold: true}` (`hold`: keep the keys down while the pose lasts). `handmouse_cancel_record()` stops it.
- `handmouse_save_gesture(gesture_id, fields)`: name, action, tolerance (0.03-0.5, higher = looser), hold (s), enabled.
- `handmouse_delete_gesture(gesture_id)`.
- `handmouse_preview()`: latest camera frame as a JPEG data URI.
- Workflow nodes: `handmouse.start` (needs `confirm`), `handmouse.stop`, `handmouse.status`, `handmouse.gestures`.

Built-in gestures: move the hand = move; quick thumb+index pinch = click, held pinch = drag; thumb+middle pinch = right click; index+middle up and moving = scroll; both hands pinched = two-finger touch (resize, zoom, rotate, pan); open palm 1 s = pause/resume. A matched custom pose takes priority over built-ins.

Game mode (`game_mode`, Ctrl+Alt+G): the stick hand is a thumbstick that holds direction keys, the look hand turns the camera with relative mouse movement, pinches on either hand are buttons. Set a game up: `handmouse_save_settings({"game_keys": {...}, "look_speed": 5})`, then `handmouse_profile("save", "<game>")`.

## AI agent (3.0)

The chat agent plans; these tools are its eyes and hands on this PC. Windows only.

- `handmouse_agent_status()`: mode and whether the agent can act here.
- `handmouse_agent_mode(mode?)`: '' reads it. `rehearse` (default: says what it would do, acts on nothing), `assist` (acts through Ducky tools and UI elements, never moves the pointer), `drive` (also real mouse and keyboard; needs "Allow Drive mode" in the agent's Settings: Hand Mouse panel → Agent). Switch only when the person asks.
- `handmouse_agent_settings(changes?)`: read the agent's settings, or change some (panic_key, talk_key, allow_drive, action_speed, talk_mode, talk_back, show_bar, voice). They live in the Hand Mouse panel's Agent view, never in the app's Settings. Change allow_drive only when the person asks.
- `handmouse_agent_look(target?)`: screenshot of the window in front, a window by title part ('UEFN', 'Notepad') or 'screen'. Returns a PNG path, `scale` and `origin` (image px × scale + origin = screen px) and a `hash` that stays equal while nothing changes.
- `handmouse_agent_elements(target?)`: the window's buttons, fields, tabs and menu items, one line each (`#id role 'name' (x,y,w,h)`). Password fields are listed, never read.
- `handmouse_agent_act(intent, target?, text?, keys?, x?, y?, window?, confirmed?)`: one action. intent: click, double_click, right_click, type, press, scroll, focus, do. Describe the target in words ('the Build Verse button', 'search field'), or give x, y on the last look image. It tries a Ducky tool first (e.g. 'build verse' → `workspace_compile_verse`), then a UI element, then input (Drive only). With "Own cursor" on (default) input clicks, scrolls and types through window messages with the agent's violet cursor, so the person's mouse and focus stay put; a result saying nothing takes the own cursor means that app (a game, a 3D viewport) needs it off. Key presses (`press`) still use the real keyboard.
- Voice turns arrive in the 'Hand Mouse voice' chat with a `[Hand Mouse voice]` note: the person can't see that chat, so never open a question card there; ask in one short spoken sentence and end the turn (their next voice message answers). A card that opens anyway is read out on the bar.
  - `needs_confirmation` back: the action can't be undone (publish, delete, send, pay, passwords, destructive commands). Ask the person; call again with `confirmed=true` only on their yes.
  - In rehearse (or when the mode forbids the rung) it returns `would` and `note` instead of acting: tell the person what it would do.
- `handmouse_agent_stop()`: stop now and let go of every held key and button.
- `handmouse_agent_off()`: the whole agent off (its run, the mic, its speech and the on-screen bar) when the person says to turn it off.
- Voice turns use Hand Mouse's own small offline speech model (set up once, about 68 MB), not Ducky's dictation.
  - Back with `stopped: true` from `handmouse_agent_act`: the person pressed Stop (the bar's button, Esc twice, the panic key or said "stop"). Don't go on with the task; ask them what to do next.
- `handmouse_agent_show(kind, target?, text?, x?, y?)`: guide without acting, for "show me where" questions. kind `point` (a pulsing pointer), `box` (outline a control) or `note` (a label), on a control named in words or x, y on the last look image; `clear` removes them.

### What the person sees and hears

- A bar at the top centre of the screen shows what the agent is doing (Listening, Thinking, Working: Clicking 'Build Verse', Paused, Stopped), the conversation, and a Stop button. A violet agent cursor glides to each target before it acts.
- Voice turns ('Hand Mouse voice' chat) start with a `[Hand Mouse]` line about what the person pointed at. A quick spoken answer already came from Ducky's voice model; your replies are read aloud sentence by sentence, so write short plain sentences before each step ("Opening the build menu.").
- Moving the mouse pauses an action; it carries on when the mouse is still. While the agent acts, the person's hand tracking steps aside.

Tuning the feel: cursor shakes at rest → raise `smoothing`; cursor overshoots when the hand stops → lower `predict`; feels behind the hand → raise `predict`, lower `smoothing`; clicks miss → raise `pinch`; walking starts too easily in game mode → raise `stick_dead`. Low `fps` (under 25) means the camera or the light is the limit, not the settings.
