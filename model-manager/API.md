# model-manager API

- `GET /status` — מצב כל מנוע: off / loading / loaded, עם כתובת.
- `POST /start` עם `{"engine": "basalt"}` — מדליק מנוע, מכבה את האחרים קודם (נעילת VRAM).
- `POST /stop` עם `{"engine": "basalt"}` — מכבה מנוע.

מנועים: basalt, ollama, comfyui. נתיבים, פורטים ופקודות הדלקה ב-`config.json`.
