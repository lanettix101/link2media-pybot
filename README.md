# Link2Media Bot

Bot de Telegram autoalojado que descarga **bajo demanda** el material multimedia de una publicación de Instagram o TikTok. Le envías uno o varios enlaces y devuelve las fotos, el carrusel o el video al mismo chat.

Trabaja solo cuando recibe un enlace: no guarda historial ni ejecuta tareas programadas.

![Python](https://img.shields.io/badge/Python-3.12+-3776AB) ![Telegram](https://img.shields.io/badge/python--telegram--bot-22.8-2CA5E0) ![Instagram](https://img.shields.io/badge/instaloader-4.16-E4405F) ![TikTok](https://img.shields.io/badge/yt--dlp-2026.12-000000)

## Alcance

- **Instagram:** posts de foto, carruseles y reels/videos.
- **TikTok:** videos, publicaciones de fotos (slideshows) y enlaces cortos `vm.`, `vt.` y `/t/`.
- **Entrega:** fotos y carruseles como documento para conservar la calidad original; videos como video.
- **Límites de Telegram:** compresión automática por encima de 50 MB y carruseles partidos en grupos de 10.
- **Operación:** autorización por ID de usuario, una descarga a la vez, temporales borrados y comando `/status`.
- **Despliegue:** proceso de larga duración; el README incluye el ejemplo de servicio systemd.

## Cómo funciona

```
Telegram (python-telegram-bot)
        │  enlaces (1–5 por mensaje)
        ▼
link2media/links.py ── normaliza Instagram / TikTok
        │
        ├── Instagram → instaloader (sesiones rotativas)
        └── TikTok    → yt-dlp (video, photo post, short link)
        │
        ▼
comprobación de tamaño ── > 50 MB → compresión (ffmpeg / Pillow)
        │
        ▼
telegram_delivery.py ── documento · video · media groups de 10
        │
        ▼
borrado de temporales en finally
```

El descargador es la única pieza que cambia según la plataforma. La normalización de enlaces, el control de tamaño, la compresión, el troceado y la entrega son comunes.

## Funcionalidades

- **Instagram:** posts de foto, carruseles y reels/videos.
- **TikTok:** videos, publicaciones de fotos (slideshows) y enlaces cortos.
- **Fotos y carruseles como documento** para conservar la calidad original.
- **Videos como video** de Telegram.
- **Carruseles largos:** se parten en grupos de hasta 10 archivos.
- **Archivos de más de 50 MB:** se comprimen para el canal multimedia de Telegram y se avisa en el caption. Si la compresión falla, se envía el enlace original.
- **Cola de un solo trabajo** para no saturar las sesiones de Instagram ni la API de Telegram.
- **Rotación de sesiones:** ante `401`, `403`, `429` o login, cambia de cuenta y deja la anterior en pausa 15 minutos.
- **Temporales:** cada enlace usa su propia carpeta y se borra al terminar, incluso si hay error.
- **`/status`:** hora del sistema, uptime del host y una medición real de velocidad de descarga.

## Requisitos

- Python 3.12 o superior.
- `ffmpeg` para comprimir archivos grandes. Si no está instalado en el sistema, `imageio-ffmpeg` incluye un binario propio.
- Una sesión válida de instaloader por cada cuenta de Instagram que se vaya a usar.

## Instalación

```bash
git clone https://github.com/lanettix101/link2media-bot.git
cd link2media-bot
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

En Debian/Ubuntu sin `python3-venv`, se puede usar `uv`:

```bash
uv venv .venv
uv pip install -r requirements.txt
```

## Configuración

Edita `.env`:

| Variable | Obligatoria | Descripción |
|---|---|---|
| `TELEGRAM_BOT_TOKEN` | Sí | Token de @BotFather. |
| `TELEGRAM_CHAT_ID` | Sí | Chat destino del aviso de inicio. |
| `TELEGRAM_ALLOWED_USER_IDS` | Sí en la práctica | Únicos IDs de usuario autorizados, separados por comas. El bot ignora a cualquier otro usuario, escriba donde escriba. |
| `INSTAGRAM_ACCOUNTS` | Para Instagram | Nombres de cuenta separados por comas. |
| `INSTAGRAM_SESSION_DIR` | No | Carpeta de sesiones. Por defecto `sessions/`. |
| `TIKTOK_COOKIES_FILE` | No | Cookies Netscape para TikTok privado o restringido. |
| `DOWNLOAD_DIR` | No | Carpeta temporal. Por defecto `temp/`. |
| `MAX_DOWNLOAD_MB` | No | Tamaño máximo de descarga antes de comprimir. Por defecto 500. |
| `MAX_URLS_PER_MESSAGE` | No | Enlaces procesados por mensaje. Por defecto 5. |
| `REQUEST_TIMEOUT` | No | Timeout de red en segundos. Por defecto 30. |
| `FFMPEG_BINARY` | No | Ruta explícita a ffmpeg. |

### Sesiones de Instagram

Cada cuenta de `INSTAGRAM_ACCOUNTS` debe tener un archivo con el mismo nombre dentro de `sessions/`:

```text
sessions/
├── cuenta_principal
└── cuenta_secundaria
```

Esos archivos los genera instaloader con `instaloader --login=cuenta_principal` y **no se versionan**. Si el bot en producción ya tiene sesiones válidas, cópialas a `sessions/` conservando el nombre de la cuenta.

### Cookies de TikTok

Para publicaciones privadas, con restricción de edad o que pidan login, exporta las cookies en formato Netscape y apunta `TIKTOK_COOKIES_FILE` a ese archivo. No lo subas al repositorio.

## Uso

```bash
python bot.py
```

En Telegram, envía uno o varios enlaces al chat autorizado:

```text
https://www.instagram.com/p/ABC123/
https://www.instagram.com/reel/XYZ789/
https://www.tiktok.com/@usuario/video/1234567890
https://www.tiktok.com/@usuario/photo/1234567890
https://vm.tiktok.com/ZMABC123/
```

Comandos:

| Comando | Descripción |
|---|---|
| `/start` | Instrucciones y formatos admitidos. |
| `/help` | Igual que `/start`. |
| `/id` | Muestra el Chat ID y el User ID actuales. |
| `/status` | Hora del sistema, tiempo encendido del host y velocidad de descarga actual. |

## Cómo se comporta con los archivos

1. Descarga el material a una carpeta temporal por enlace.
2. Las fotos y los elementos de carrusel se envían como **documentos**.
3. Los videos se envían como **video**.
4. Si un archivo supera los **50 MB** de la Bot API de Telegram:
   - se comprime a MP4 (video) o JPEG (foto) para que quepa;
   - se envía por el canal multimedia normal de Telegram;
   - el caption empieza avisando de que el original superaba el límite y que se aplicó compresión;
   - si la compresión no es posible, se envía el enlace original.
5. Los temporales se borran al terminar, incluso si hay error.

Las fotos y carruseles se parten en grupos de 10 elementos. El caption solo se pone en el primer elemento de cada envío.

## Estructura

```text
link2media-bot/
├── bot.py                       # Entrada: polling, autorización, cola
├── link2media/
│   ├── config.py                # Variables de entorno
│   ├── links.py                 # Extracción y normalización de enlaces
│   ├── instagram_dl.py          # Posts, carruseles y reels
│   ├── tiktok_dl.py             # Video, fotos y enlaces cortos
│   ├── compression.py           # Compresión de video/imagen
│   ├── telegram_delivery.py     # Documentos, videos, grupos y fallbacks
│   ├── models.py
│   └── errors.py
├── tests/
├── requirements.txt
├── requirements-dev.txt
├── .env.example
├── LICENSE
└── .gitignore
```

## Pruebas

```bash
pip install -r requirements-dev.txt
pytest -q
```

Las 8 pruebas unitarias cubren la normalización de enlaces de Instagram y TikTok, los enlaces cortos, la deduplicación, el troceado de grupos de 10 y el truncado de captions en UTF-16. Las pruebas reales requieren sesiones de Instagram, enlaces públicos y el token del bot.

## Despliegue como servicio

Ejemplo de unidad systemd:

```ini
[Unit]
Description=Link2Media Bot
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=tu_usuario
WorkingDirectory=/ruta/a/link2media-bot
ExecStart=/ruta/a/link2media-bot/.venv/bin/python bot.py
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now link2media-bot
sudo systemctl status link2media-bot
```

El aviso de inicio se envía a `TELEGRAM_CHAT_ID` al arrancar. Si el envío falla, el error queda en el log pero el bot sigue arrancando.

## Problemas frecuentes

- **Instagram pide login o responde 401/429**: la sesión caducó o está limitada. Renueva el archivo de sesión y vuelve a copiarlo a `sessions/`.
- **TikTok privado o bloqueado por región**: configura cookies con una cuenta que pueda verlo; el bot no evita restricciones geográficas.
- **`ffmpeg no está disponible`**: instala `ffmpeg` o revisa que `imageio-ffmpeg` se haya instalado correctamente. Sin ffmpeg, los archivos de más de 50 MB se responden con el enlace.
- **Telegram rechaza un archivo**: revisa los límites de la Bot API. El bot ya comprime por encima de 50 MB, pero un archivo corrupto o con un codec extraño puede fallar.
- **El bot no responde**: comprueba que tu ID esté en `TELEGRAM_ALLOWED_USER_IDS` y que no haya otra instancia usando el mismo token (conflicto 409 en `getUpdates`).

## Seguridad y alcance

- El bot descarga contenido de plataformas de terceros. Úsalo solo con material sobre el que tengas derechos y respeta los términos de servicio de Instagram, TikTok y Telegram.
- El software se entrega tal cual, sin garantías. El autor no se hace responsable del uso que se le dé.

## Licencia

MIT. Consulta [LICENSE](LICENSE).

Copyright (c) 2026 Luis Lanetti.

## ¿Necesitas algo similar?

Si quieres una versión adaptada a tu flujo (otra plataforma, otra salida, otro límite) puedes contactarme por:

- Email: lanettix101@gmail.com
- WhatsApp: https://wa.me/573103032400
- Portfolio: https://lanettix101.github.io/lanetting-web/portfolio
