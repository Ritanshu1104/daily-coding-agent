import argparse
import os
import re
import time
import requests
from dotenv import load_dotenv
from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeoutError

load_dotenv()

LLM_PROVIDER = os.getenv("LLM_PROVIDER", "gemini").lower()
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
OLLAMA_URL = os.getenv("OLLAMA_URL", "http://localhost:11434/api/generate")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "qwen2.5-coder:7b")
LEETCODE_LANG = os.getenv("LEETCODE_LANG", "Python3")
MAX_ATTEMPTS = int(os.getenv("MAX_ATTEMPTS", "3"))

PROFILE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "browser_profile")


def get_daily_question() -> dict:
    """Fetch today's LeetCode Daily Challenge metadata and Python3 starter code via GraphQL."""
    url = "https://leetcode.com/graphql"
    query = """
    query questionOfToday {
      activeDailyCodingChallengeQuestion {
        date
        link
        question {
          questionId
          title
          titleSlug
          difficulty
          content
          codeSnippets {
            lang
            langSlug
            code
          }
        }
      }
    }
    """
    resp = requests.post(url, json={"query": query}, timeout=15)
    resp.raise_for_status()
    data = resp.json()["data"]["activeDailyCodingChallengeQuestion"]
    q = data["question"]

    starter_code = ""
    target_slug = "python3" if LEETCODE_LANG.lower() == "python3" else "python"
    for snippet in q.get("codeSnippets", []):
        if snippet["langSlug"] == target_slug:
            starter_code = snippet["code"]
            break

    # Strip HTML tags from problem description for cleaner LLM prompt
    clean_content = re.sub(r"<[^>]+>", " ", q.get("content", ""))
    clean_content = re.sub(r"\s+", " ", clean_content).strip()

    return {
        "date": data["date"],
        "title": q["title"],
        "slug": q["titleSlug"],
        "difficulty": q["difficulty"],
        "url": f"https://leetcode.com{data['link']}",
        "content": clean_content,
        "starter_code": starter_code,
    }


def extract_code_block(text: str) -> str:
    """Extract Python code from markdown fences if present."""
    match = re.search(r"```(?:python3?|py)?\s*\n(.*?)```", text, re.DOTALL | re.IGNORECASE)
    if match:
        return match.group(1).strip()
    return text.strip()


def solve_with_llm(question: dict, previous_error: str | None = None) -> str:
    """Generate a Python solution using a free LLM (Gemini free tier or local Ollama)."""
    prompt = f"""Solve the following LeetCode problem in {LEETCODE_LANG}.
Return ONLY the complete, valid {LEETCODE_LANG} code that fits the starter code signature. Do not include explanations.

Problem: {question['title']} ({question['difficulty']})
Description:
{question['content'][:6000]}

Starter Code:
```python
{question['starter_code']}
```
"""
    if previous_error:
        prompt += f"""
Your previous attempt failed with the following error/result:
{previous_error}
Please fix the bug or optimize the time/space complexity and return ONLY the corrected code.
"""

    if LLM_PROVIDER == "ollama":
        resp = requests.post(
            OLLAMA_URL,
            json={"model": OLLAMA_MODEL, "prompt": prompt, "stream": False},
            timeout=120,
        )
        resp.raise_for_status()
        raw_text = resp.json().get("response", "")
        return extract_code_block(raw_text)

    # Default: Google Gemini free tier
    if not GEMINI_API_KEY or GEMINI_API_KEY == "your_free_gemini_api_key_here":
        raise ValueError(
            "GEMINI_API_KEY is not set. Get a free key at https://aistudio.google.com/apikey "
            "and add it to your .env file, or set LLM_PROVIDER=ollama."
        )

    from google import genai

    client = genai.Client(api_key=GEMINI_API_KEY)
    response = client.models.generate_content(
        model=GEMINI_MODEL,
        contents=prompt,
    )
    return extract_code_block(response.text or "")


def alert_user_for_verification(reason: str) -> None:
    """Notify the user to complete bot verification or login in the visible browser."""
    print("\a", end="", flush=True)  # Terminal bell
    print("\n" + "=" * 60)
    print(f"[ACTION REQUIRED] {reason}")
    print("Please complete it in the open browser window.")
    input("Press ENTER here once you are done to continue...")
    print("=" * 60 + "\n")


def check_human_verification(page) -> None:
    """Detect Cloudflare/Turnstile/CAPTCHA or login walls and pause for the user."""
    url = page.url.lower()
    if "accounts/login" in url:
        alert_user_for_verification("LeetCode login required.")
        return

    body_text = ""
    try:
        body_text = page.inner_text("body").lower()
    except Exception:
        pass

    verification_signals = [
        "verify you are human",
        "checking your browser",
        "just a moment",
        "cloudflare",
        "captcha",
    ]
    if any(sig in body_text for sig in verification_signals):
        alert_user_for_verification("Bot verification / CAPTCHA detected!")


def ensure_python_selected(page) -> None:
    """Ensure Python3 (or Python) is selected in the LeetCode editor."""
    try:
        lang_btn = page.locator("button:has-text('Python3'), button:has-text('Python'), button:has-text('C++'), button:has-text('Java')").first
        current_lang = lang_btn.inner_text(timeout=5000).strip()
        if LEETCODE_LANG.lower() in current_lang.lower():
            return
        lang_btn.click()
        page.locator(f"div[role='menuitem']:has-text('{LEETCODE_LANG}'), li:has-text('{LEETCODE_LANG}')").first.click()
        time.sleep(1)
    except Exception as e:
        print(f"[WARN] Could not auto-select {LEETCODE_LANG} (it may already be selected): {e}")


def insert_code_into_editor(page, code: str) -> None:
    """Insert generated code into LeetCode's Monaco editor."""
    # Wait for Monaco editor to be ready
    page.wait_for_selector(".monaco-editor", timeout=20000)
    success = page.evaluate(
        """(newCode) => {
            if (window.monaco && window.monaco.editor) {
                const models = window.monaco.editor.getModels();
                if (models && models.length > 0) {
                    models[0].setValue(newCode);
                    return true;
                }
            }
            return false;
        }""",
        code,
    )
    if not success:
        raise RuntimeError("Failed to set code in Monaco editor.")


def submit_and_wait(page) -> tuple[bool, str]:
    """Click Submit and wait for the judging result."""
    submit_btn = page.locator("button[data-e2e-locator='console-submit-button'], button:has-text('Submit')").first
    submit_btn.click()
    print("[INFO] Submitted solution. Waiting for result...")

    # Check if bot verification pops up right after clicking Submit
    time.sleep(2)
    check_human_verification(page)

    # Wait for submission result
    result_locator = page.locator("[data-e2e-locator='submission-result']").first
    try:
        result_locator.wait_for(state="visible", timeout=45000)
        status = result_locator.inner_text().strip()
        accepted = "accepted" in status.lower()
        return accepted, status
    except PlaywrightTimeoutError:
        check_human_verification(page)
        return False, "Timed out waiting for submission result."


def get_gfg_potd() -> dict:
    """Fetch today's GeeksforGeeks Problem of the Day metadata."""
    url = "https://practiceapi.geeksforgeeks.org/api/vr/problems-of-day/problem/today/"
    resp = requests.get(url, timeout=15)
    resp.raise_for_status()
    data = resp.json()
    return {
        "date": data.get("date", "today"),
        "title": data.get("problem_name", "GFG Problem of the Day"),
        "difficulty": data.get("difficulty", "Unknown"),
        "url": data.get("problem_url", "https://www.geeksforgeeks.org/problem-of-the-day"),
        "content": "",
        "starter_code": "",
    }


def solve_gfg_potd(context) -> None:
    """Open GeeksforGeeks POTD, generate a Python3 solution, and submit it."""
    print("\n[INFO] Fetching today's GeeksforGeeks Problem of the Day...")
    question = get_gfg_potd()
    print(f"[INFO] GFG POTD ({question['date']}): {question['title']} [{question['difficulty']}]")
    print(f"[INFO] URL: {question['url']}")

    page = context.new_page()
    page.goto(question["url"], wait_until="domcontentloaded")
    time.sleep(3)
    check_human_verification(page)

    # Check if GFG requires login
    try:
        if page.locator("button:has-text('Login to Submit'), a:has-text('Sign In'), button:has-text('Sign In')").first.is_visible(timeout=2500):
            alert_user_for_verification("Not logged in to GeeksforGeeks. Please log in first.")
    except Exception:
        pass

    try:
        if page.locator("text=/^Solved$/i").first.is_visible(timeout=3000):
            print("[INFO] GFG POTD is already solved! Skipping...")
            return
    except Exception:
        pass

    # Check if GFG requires login before Submit is visible
    if page.locator("button:has-text('Login to Submit'), a:has-text('Sign In')").count() > 0:
        if page.locator("button:has-text('Submit')").count() == 0:
            alert_user_for_verification("GeeksforGeeks login required so the Submit button appears.")

    # Extract problem description from GFG page
    try:
        desc_el = page.locator("[class*='problems_problem_content'], .problem-statement").first
        question["content"] = desc_el.inner_text(timeout=10000).strip()
    except Exception:
        question["content"] = page.inner_text("body")[:5000]

    # Select Python3 on GFG
    try:
        lang_dropdown = page.locator("div[class*='language_dropdown'], button:has-text('C++'), button:has-text('Java'), button:has-text('Python3')").first
        if "python3" not in lang_dropdown.inner_text(timeout=5000).lower():
            lang_dropdown.click()
            page.locator("text=Python3").first.click()
            time.sleep(1)
    except Exception as e:
        print(f"[WARN] Could not auto-select Python3 on GFG: {e}")

    # Read starter code from Ace or Monaco editor
    try:
        question["starter_code"] = page.evaluate(
            """() => {
                if (window.ace) {
                    const editors = document.querySelectorAll('.ace_editor');
                    if (editors.length > 0) return window.ace.edit(editors[0]).getValue();
                }
                if (window.monaco && window.monaco.editor) {
                    const models = window.monaco.editor.getModels();
                    if (models.length > 0) return models[0].getValue();
                }
                return '';
            }"""
        )
    except Exception:
        question["starter_code"] = ""

    previous_error = None
    for attempt in range(1, MAX_ATTEMPTS + 1):
        print(f"\n[INFO] GFG Attempt {attempt}/{MAX_ATTEMPTS}: Generating Python3 solution via {LLM_PROVIDER}...")
        code = solve_with_llm(question, previous_error=previous_error)

        inserted = page.evaluate(
            """(newCode) => {
                if (window.ace) {
                    const editors = document.querySelectorAll('.ace_editor');
                    if (editors.length > 0) {
                        window.ace.edit(editors[0]).setValue(newCode, -1);
                        return true;
                    }
                }
                if (window.monaco && window.monaco.editor) {
                    const models = window.monaco.editor.getModels();
                    if (models.length > 0) {
                        models[0].setValue(newCode);
                        return true;
                    }
                }
                return false;
            }""",
            code,
        )
        if not inserted:
            raise RuntimeError("Failed to insert code into GFG editor.")

        submit_btn = page.locator("button:has-text('Submit'), [class*='submit_button']").last
        submit_btn.scroll_into_view_if_needed()
        submit_btn.click()
        print("[INFO] Submitted GFG solution. Waiting for result...")
        time.sleep(3)
        check_human_verification(page)

        try:
            result_el = page.locator("text=/Problem Solved Successfully|Wrong Answer|Time Limit Exceeded|Runtime Error|Compilation Error/i").first
            result_el.wait_for(state="visible", timeout=45000)
            status = result_el.inner_text().strip()
            print(f"[GFG RESULT] {status}")
            if "problem solved successfully" in status.lower():
                print("[SUCCESS] GFG POTD solved and accepted!")
                return
            previous_error = status
        except PlaywrightTimeoutError:
            previous_error = "Timed out waiting for GFG submission result."
            print(f"[GFG RESULT] {previous_error}")

    print("[FAILED] Could not get Accepted on GFG POTD within max attempts.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Free LeetCode & GeeksforGeeks Daily Solver Agent")
    parser.add_argument("--leetcode", action="store_true", help="Solve only LeetCode Daily Challenge")
    parser.add_argument("--gfg", action="store_true", help="Solve only GeeksforGeeks POTD")
    args = parser.parse_args()

    run_lc = args.leetcode or not args.gfg
    run_gfg = args.gfg or not args.leetcode
    with sync_playwright() as p:
        launch_kwargs = {
            "user_data_dir": PROFILE_DIR,
            "headless": False,
            "viewport": {"width": 1280, "height": 850},
            "args": ["--disable-blink-features=AutomationControlled"],
            "ignore_default_args": ["--enable-automation"],
        }
        try:
            context = p.chromium.launch_persistent_context(channel="chrome", **launch_kwargs)
        except Exception:
            context = p.chromium.launch_persistent_context(**launch_kwargs)

        if run_lc:
            print("[INFO] Fetching today's LeetCode Daily Challenge...")
            question = get_daily_question()
            print(f"[INFO] Daily Challenge ({question['date']}): {question['title']} [{question['difficulty']}]")
            print(f"[INFO] URL: {question['url']}")

            page = context.pages[0] if context.pages else context.new_page()
            page.goto(question["url"], wait_until="domcontentloaded")
            time.sleep(3)

            check_human_verification(page)

            # Check if LeetCode requires login
            try:
                if page.locator("a:has-text('Sign in'), a[href*='accounts/login']").first.is_visible(timeout=2500):
                    alert_user_for_verification("Not logged in to LeetCode. Please log in first.")
            except Exception:
                pass

            already_solved = False
            try:
                if page.locator("text=/^Solved$/i").first.is_visible(timeout=3000):
                    print("[INFO] LeetCode Daily Challenge is already solved! Skipping...")
                    already_solved = True
            except Exception:
                pass

            if not already_solved:
                ensure_python_selected(page)

                previous_error = None
                for attempt in range(1, MAX_ATTEMPTS + 1):
                    print(f"\n[INFO] Attempt {attempt}/{MAX_ATTEMPTS}: Generating {LEETCODE_LANG} solution via {LLM_PROVIDER}...")
                    code = solve_with_llm(question, previous_error=previous_error)
                    print("[INFO] Inserting code into editor...")
                    insert_code_into_editor(page, code)

                    accepted, status = submit_and_wait(page)
                    print(f"[RESULT] {status}")
                    if accepted:
                        print("[SUCCESS] Daily challenge solved and accepted!")
                        break
                    previous_error = status
                else:
                    print("[FAILED] Could not get Accepted within max attempts.")

        if run_gfg:
            solve_gfg_potd(context)

        input("\nPress ENTER to close the browser...")
        context.close()


if __name__ == "__main__":
    main()
