<div align="center">

<img src="docs/assets/hero-banner.svg" alt="SRM Student Hub" width="100%" />

<br />

<p>
  <a href="https://srm-student-hub-1.onrender.com/"><img src="https://img.shields.io/badge/Live_Portal-Open_App-ffaa00?style=for-the-badge&logoColor=black" alt="Live Portal" /></a>
  <img src="https://img.shields.io/badge/Platform-PWA_Mobile_%26_Desktop-18181b?style=for-the-badge" alt="PWA Mobile & Desktop" />
  <img src="https://img.shields.io/badge/Regulations-2021_%26_2026%2B-18181b?style=for-the-badge" alt="2021 and 2026+ Regulations" />
  <img src="https://img.shields.io/badge/Hosting-Render-18181b?style=for-the-badge&logo=render&logoColor=white" alt="Render" />
</p>

<p>
  <img src="https://img.shields.io/badge/Python-3.11%2B-18181b?style=flat-square&logo=python&logoColor=3776AB" alt="Python" />
  <img src="https://img.shields.io/badge/Flask-3.0-18181b?style=flat-square&logo=flask&logoColor=ffffff" alt="Flask" />
  <img src="https://img.shields.io/badge/JavaScript-Vanilla_SPA-18181b?style=flat-square&logo=javascript&logoColor=F7DF1E" alt="JavaScript" />
  <img src="https://img.shields.io/badge/HTML5_%26_CSS3-Glass_UI-18181b?style=flat-square&logo=html5&logoColor=E34F26" alt="HTML5 & CSS3" />
  <img src="https://img.shields.io/badge/PWA-Service_Worker-18181b?style=flat-square&logo=pwa&logoColor=ffaa00" alt="PWA" />
  <img src="https://img.shields.io/badge/NumPy-CRNN_OCR-18181b?style=flat-square&logo=numpy&logoColor=4DABCF" alt="NumPy" />
  <img src="https://img.shields.io/badge/PostgreSQL-Production-18181b?style=flat-square&logo=postgresql&logoColor=4169E1" alt="PostgreSQL" />
  <img src="https://img.shields.io/badge/SQLite-Local-18181b?style=flat-square&logo=sqlite&logoColor=003B57" alt="SQLite" />
  <img src="https://img.shields.io/badge/Gunicorn-WSGI-18181b?style=flat-square&logo=gunicorn&logoColor=499848" alt="Gunicorn" />
</p>

<p>
  <a href="https://srm-student-hub-1.onrender.com/">Live App</a> &nbsp;·&nbsp;
  <a href="#preview">Preview</a> &nbsp;·&nbsp;
  <a href="#modules">Modules</a> &nbsp;·&nbsp;
  <a href="#themes">Themes</a> &nbsp;·&nbsp;
  <a href="#architecture">Architecture</a>
</p>

</div>

<img src="docs/assets/divider.svg" alt="" width="100%" />

## Preview

<div align="center">
  <img src="docs/screenshots/hero-showcase.png" alt="SRM Student Hub on MacBook Pro and iPhone 16 Pro" width="100%" />
</div>

<br />

<details open>
  <summary><strong>Interactive Walkthrough</strong> — Auth, Safe Bunk Engine, 2026+ Marks, Timetable &amp; Themes</summary>
  <br />
  <div align="center">
    <img src="docs/assets/walkthrough.gif" alt="SRM Student Hub Walkthrough" width="92%" />
  </div>
</details>

<img src="docs/assets/divider.svg" alt="" width="100%" />

## Modules

<div align="center">
  <img src="docs/screenshots/academics-showcase.png" alt="Smart Portal Auth, 2026+ Marks & CGPA, and Day-Order Timetable" width="100%" />
</div>

<br />

| Module | What It Does |
| :--- | :--- |
| **Academia & Portal Sync** | Parallel session sync across Academia, Student Portal, and CampusWeb with automated CRNN CAPTCHA solving |
| **Safe Bunk & Recovery Planner** | Per-subject 75% margin tracker, exact shortage class counts, and target safe-by recovery dates |
| **2021 & 2026+ CGPA Predictor** | Auto-detects regulation (`60/40` and `50/50`), tracks internals, and estimates credit-weighted GPA |
| **Day-Order Timetable** | Batch 1 &amp; Batch 2 auto-detection, active slot highlighting, academic calendar day-orders, and holiday alerts |
| **Music Lounge & Campus Hub** | Liquid-glass music player with playlist import &amp; lyrics, section chat, leaderboards, Spotted feed, cab sharing &amp; events |
| **Installable PWA & Push Alerts** | Offline Service Worker caching and background Web Push notifications for classes and mess updates |

<img src="docs/assets/divider.svg" alt="" width="100%" />

## Themes

Switch visual themes on the fly with dedicated typography, HUD telemetry bars, audio cues, and transitions.

<div align="center">
  <img src="docs/screenshots/themes-showcase.png" alt="Obsidian Glass, Nothing OS, and GTA VI Leonida Themes" width="100%" />
</div>

<br />

<div align="center">

| Obsidian Glass | Nothing OS | GTA VI Leonida | Shubh Stage | Hero &amp; Motorsport Editions |
| :---: | :---: | :---: | :---: | :---: |
| 3D Tilt ID + Amber Glow | Dot-Matrix + Glyph HUD | Vice Neon + Wanted HUD | Concert Stage + Audio | F1 Ferrari · Batman · Iron Man · Spider-Man · Naruto · Optimus · Groot |

</div>

<img src="docs/assets/divider.svg" alt="" width="100%" />

## Architecture

```mermaid
flowchart LR
    Client["PWA Client (Mobile & Desktop)"] -->|REST API| Server["Flask Server (Gunicorn)"]
    Server --> Academia["Academia Fast HTTP Client"]
    Server --> Portal["Student Portal Scraper"]
    Server --> CampusWeb["CampusWeb Scraper"]
    Portal --> OCR["CRNN CAPTCHA OCR"]
    Server --> DB[("SQLite / PostgreSQL")]
    Server --> Push["Web Push & Music Proxy"]
```

> [!NOTE]
> **Zero Password Retention:** Student credentials are used strictly for live portal authentication and are never stored in the database.

<br />

<div align="center">
  <sub>Built by <strong>Lalit Kishore</strong></sub>
</div>
