# Free LeetCode and GFG Daily Solver Agent

An AI agent that automatically fetches LeetCode's Daily Challenge, solves it in **Python3** using a **100% free LLM** (Google Gemini free tier or local Ollama), submits it via Playwright, and pauses to alert you whenever **bot verification (CAPTCHA/Cloudflare)** or login is needed.

## Setup

1. **Create and activate a virtual environment (`leetcode_agent`), then install dependencies**:
   ```powershell
   python -m venv leetcode_agent
   .\leetcode_agent\Scripts\Activate.ps1
   pip install -r requirements.txt
   playwright install chromium
   ```

2. **Configure your free LLM**:
   Copy `.env.example` to `.env`:
   ```powershell
   Copy-Item .env.example .env
   ```
   - **Option A (Recommended): Google Gemini Free Tier**
     Get a free API key at https://aistudio.google.com/apikey and paste it into `GEMINI_API_KEY` in `.env`.
   - **Option B: 100% Local & Offline (Ollama)**
     Install [Ollama](https://ollama.com), run `ollama pull qwen2.5-coder:7b`, and set `LLM_PROVIDER=ollama` in `.env`.

3. **Run the agent**:
   ```powershell
   python agent.py
   ```
   - On the first run, log in to LeetCode in the opened browser window and press `Enter` in the terminal. Your session is saved in `browser_profile/` so you won't need to log in every day.
   - If Cloudflare/CAPTCHA appears, the terminal will beep and pause until you complete it and press `Enter`.

Thank you
