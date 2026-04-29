import json
import os
import re
import sys
from datetime import datetime

from flask import Flask, flash, redirect, render_template_string, request, url_for

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

BACKEND_PATHS = [
    os.path.join(BASE_DIR, "backend"),
    os.path.join(BASE_DIR, "../backend"),
]

for backend_path in BACKEND_PATHS:
    backend_path = os.path.abspath(backend_path)
    if os.path.exists(backend_path) and backend_path not in sys.path:
        sys.path.append(backend_path)

from blog_generator import (  # noqa: E402
    build_initial_blog_prompt,
    build_update_blog_prompt,
    call_gemini,
    classify_update_intent,
    postprocess_html,
    repair_html_if_needed,
    tavily_search,
    validate_html_requirements,
)

app = Flask(__name__)
app.secret_key = os.environ.get("FLASK_SECRET_KEY", "dev-secret-key-change-me")

# Stores generated blogs during the current local session only.
BLOG_HISTORY = []


def load_app_config():
    possible_paths = [
        os.path.join(BASE_DIR, "config.json"),
        os.path.join(BASE_DIR, "../config.json"),
    ]

    for path in possible_paths:
        path = os.path.abspath(path)
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f), os.path.dirname(path)

    return {}, BASE_DIR


def safe_filename(text):
    text = text.strip().replace(" ", "_")
    text = re.sub(r"[^a-zA-Z0-9_\-]", "", text)
    return text[:60] if text else "blog"


def sanitize_html(html):
    """
    Keeps the generated blog as a complete HTML document while removing unsafe runtime content.
    The final blog is also rendered inside a sandboxed iframe in the UI.
    """
    if not html:
        return ""

    # Remove runtime/active content from the generated blog.
    html = re.sub(r"<script\b[^<]*(?:(?!</script>)<[^<]*)*</script>", "", html, flags=re.IGNORECASE)
    html = re.sub(r"<iframe\b[^<]*(?:(?!</iframe>)<[^<]*)*</iframe>", "", html, flags=re.IGNORECASE)
    html = re.sub(r"<object\b[^<]*(?:(?!</object>)<[^<]*)*</object>", "", html, flags=re.IGNORECASE)
    html = re.sub(r"<embed\b[^>]*>", "", html, flags=re.IGNORECASE)

    # Remove inline JavaScript event handlers such as onclick="..." or onload='...'.
    html = re.sub(r"\s+on\w+\s*=\s*\"[^\"]*\"", "", html, flags=re.IGNORECASE)
    html = re.sub(r"\s+on\w+\s*=\s*'[^']*'", "", html, flags=re.IGNORECASE)

    # Block javascript: URLs in href/src attributes.
    html = re.sub(r"(href|src)\s*=\s*\"javascript:[^\"]*\"", r'\1="#"', html, flags=re.IGNORECASE)
    html = re.sub(r"(href|src)\s*=\s*'javascript:[^']*'", r"\1='#'", html, flags=re.IGNORECASE)

    return html.strip()


def save_blog(blog_html, topic, region):
    """
    Previously this function wrote generated HTML to an `output` folder on disk.
    The application no longer saves files to disk — instead we return a filename
    identifier. The actual HTML remains available in-memory via the returned
    dicts (e.g. `blog_html` fields) so callers can use or display it directly.
    """

    file_name = f"blog_{safe_filename(topic)}_{safe_filename(region)}.html"
    return file_name


def chat_history_to_text(chat_messages):
    if not chat_messages:
        return ""

    lines = []
    for msg in chat_messages[-12:]:
        role = msg.get("role", "user")
        content = msg.get("content", "")
        lines.append(f"{role.upper()}: {content}")
    return "\n".join(lines)


def finalize_blog_html(raw_html, topic, region, snippets, links, images):
    """
    Enforces the assignment-required blog format before rendering:
    full HTML5 document, CSS, one h1, multiple h2 sections, visible meta description,
    image with alt text, references, and no script tags.
    """
    final_html = postprocess_html(raw_html, topic, region, links, images)
    final_html = repair_html_if_needed(final_html, topic, region, snippets, links, images)
    final_html = postprocess_html(final_html, topic, region, links, images)

    validation = validate_html_requirements(final_html)

    # The backend repair function includes a deterministic fallback. This final check
    # protects the UI from showing partial LLM responses.
    if not validation["valid"]:
        final_html = repair_html_if_needed(final_html, topic, region, snippets, links, images)

    return sanitize_html(final_html)


def generate_new_blog(topic, region):
    snippets, links, images = tavily_search(topic, region)

    prompt = build_initial_blog_prompt(
        topic=topic,
        region=region,
        snippets=snippets,
        links=links,
        images=images,
    )

    raw_blog_html = call_gemini(prompt)
    clean_blog_html = finalize_blog_html(raw_blog_html, topic, region, snippets, links, images)
    saved_path = save_blog(clean_blog_html, topic, region)

    now = datetime.now().strftime("%d %b %Y, %I:%M %p")

    return {
        "topic": topic,
        "region": region,
        "blog_html": clean_blog_html,
        "saved_path": saved_path,
        "snippets": snippets,
        "links": links,
        "images": images,
        "chat_messages": [],
        "created_at": now,
        "updated_at": now,
    }


def update_existing_blog(selected_index, user_prompt):
    blog_item = BLOG_HISTORY[selected_index]

    update_plan = classify_update_intent(
        user_prompt=user_prompt,
        current_topic=blog_item["topic"],
        current_region=blog_item["region"],
    )

    new_topic = update_plan.get("topic") or blog_item["topic"]
    new_region = update_plan.get("region") or blog_item["region"]
    needs_fresh_search = bool(update_plan.get("needs_fresh_search", False))

    if needs_fresh_search:
        snippets, links, images = tavily_search(new_topic, new_region)
    else:
        snippets = blog_item.get("snippets", [])
        links = blog_item.get("links", [])
        images = blog_item.get("images", [])

    update_prompt = build_update_blog_prompt(
        current_blog_html=blog_item["blog_html"],
        user_prompt=user_prompt,
        topic=new_topic,
        region=new_region,
        snippets=snippets,
        links=links,
        images=images,
        chat_history_text=chat_history_to_text(blog_item.get("chat_messages", [])),
    )

    raw_updated_html = call_gemini(update_prompt)
    clean_updated_html = finalize_blog_html(raw_updated_html, new_topic, new_region, snippets, links, images)
    saved_path = save_blog(clean_updated_html, new_topic, new_region)

    blog_item["topic"] = new_topic
    blog_item["region"] = new_region
    blog_item["blog_html"] = clean_updated_html
    blog_item["saved_path"] = saved_path
    blog_item["snippets"] = snippets
    blog_item["links"] = links
    blog_item["images"] = images
    blog_item["updated_at"] = datetime.now().strftime("%d %b %Y, %I:%M %p")

    assistant_note = update_plan.get("assistant_note") or "Blog updated."
    if "remove image" in user_prompt.lower() or "remove the image" in user_prompt.lower():
        assistant_note = "Blog updated. One relevant image is retained because the assignment requires image alt text."
    if "remove reference" in user_prompt.lower() or "remove references" in user_prompt.lower():
        assistant_note = "Blog updated. References are retained because the assignment requires clickable citation links."

    blog_item.setdefault("chat_messages", []).append({
        "role": "user",
        "content": user_prompt,
        "time": datetime.now().strftime("%I:%M %p"),
    })
    blog_item.setdefault("chat_messages", []).append({
        "role": "bot",
        "content": assistant_note,
        "time": datetime.now().strftime("%I:%M %p"),
    })

    return blog_item


HTML_PAGE = """
<!doctype html>
<html lang="en">
<head>
    <meta charset="utf-8">
    <title>Dynamic Blog-Generating Chatbot</title>

    <style>
        * {
            box-sizing: border-box;
        }

        body {
            margin: 0;
            font-family: Arial, sans-serif;
            background: #f3f6fa;
            color: #1f2937;
        }

        .container {
            max-width: 1280px;
            margin: auto;
            padding: 24px;
        }

        .header {
            background: linear-gradient(135deg, #1e3a8a, #2563eb);
            color: white;
            padding: 28px;
            border-radius: 20px;
            margin-bottom: 24px;
            box-shadow: 0 8px 20px rgba(0,0,0,0.10);
        }

        .header h1 {
            margin: 0;
            font-size: 34px;
            line-height: 1.2;
        }

        .layout {
            display: grid;
            grid-template-columns: 340px 1fr;
            gap: 22px;
            align-items: start;
        }

        .card,
        .blog-card,
        .prompt-card {
            background: white;
            padding: 22px;
            border-radius: 18px;
            box-shadow: 0 8px 20px rgba(0,0,0,0.08);
        }

        .card {
            position: sticky;
            top: 20px;
        }

        .card h2,
        .blog-card h2,
        .prompt-card h2 {
            margin-top: 0;
            color: #1e3a8a;
        }

        label {
            display: block;
            margin-top: 16px;
            margin-bottom: 8px;
            font-weight: bold;
        }

        input,
        textarea {
            width: 100%;
            padding: 12px;
            border: 1px solid #cbd5e1;
            border-radius: 10px;
            font-size: 15px;
            font-family: Arial, sans-serif;
        }

        textarea {
            resize: vertical;
            min-height: 90px;
        }

        button {
            border: none;
            border-radius: 10px;
            background: #2563eb;
            color: white;
            font-weight: bold;
            font-size: 15px;
            cursor: pointer;
        }

        button:hover {
            background: #1d4ed8;
        }

        button:disabled {
            opacity: 0.75;
            cursor: not-allowed;
        }

        .generate-btn {
            width: 100%;
            padding: 13px;
            margin-top: 20px;
        }

        .update-btn {
            width: 180px;
            padding: 13px;
        }

        .history-box {
            margin-top: 24px;
            border-top: 1px solid #e2e8f0;
            padding-top: 16px;
        }

        .history-box h3 {
            margin: 0 0 12px;
            font-size: 16px;
            color: #1e3a8a;
        }

        .history-item {
            display: block;
            padding: 12px;
            margin-bottom: 8px;
            border-radius: 10px;
            background: #f8fafc;
            color: #1f2937;
            text-decoration: none;
            font-size: 14px;
            border: 1px solid #e2e8f0;
            line-height: 1.4;
        }

        .history-item:hover {
            background: #eff6ff;
        }

        .history-item.active {
            background: #2563eb;
            color: white;
            border-color: #2563eb;
        }

        .main-stack {
            display: grid;
            gap: 22px;
        }

        .error {
            background: #fef2f2;
            color: #991b1b;
            border: 1px solid #fecaca;
            padding: 12px 14px;
            border-radius: 10px;
            margin-bottom: 16px;
        }

        .selected-session {
            display: none;
        }

        .blog-card .blog-header-row h2 {
            margin-bottom: 6px;
        }

        .blog-card {
            position: relative;
            min-height: 300px;
        }

        .blog-frame {
            width: 100%;
            height: 950px;
            border: 1px solid #cbd5e1;
            border-radius: 14px;
            background: white;
        }

        .empty {
            text-align: center;
            color: #64748b;
            padding: 90px 20px;
        }

        .chat-history {
            border: 1px solid #e2e8f0;
            background: #f8fafc;
            border-radius: 14px;
            padding: 14px;
            max-height: 260px;
            overflow-y: auto;
            margin-bottom: 16px;
        }

        .chat-empty {
            color: #64748b;
            font-size: 14px;
            padding: 8px;
        }

        .message {
            max-width: 86%;
            padding: 11px 13px;
            border-radius: 12px;
            margin-bottom: 10px;
            line-height: 1.45;
            font-size: 14px;
        }

        .message .role {
            display: block;
            font-weight: bold;
            margin-bottom: 4px;
            font-size: 12px;
        }

        .message .time {
            display: block;
            margin-top: 5px;
            color: #64748b;
            font-size: 11px;
        }

        .message.user {
            margin-left: auto;
            background: #dbeafe;
            color: #0f172a;
        }

        .message.bot {
            margin-right: auto;
            background: #ffffff;
            border: 1px solid #e2e8f0;
            color: #0f172a;
        }

        .prompt-card {
            padding: 18px 22px;
        }

        .prompt-card h2 {
            margin-bottom: 12px;
        }

        .prompt-form {
            display: grid;
            grid-template-columns: 1fr 180px;
            gap: 14px;
            align-items: end;
        }

        .loading-panel {
            display: none;
            position: absolute;
            inset: 22px;
            z-index: 20;
            background: rgba(255, 255, 255, 0.96);
            border: 1px solid #dbeafe;
            border-radius: 16px;
            box-shadow: 0 8px 24px rgba(15, 23, 42, 0.12);
            align-items: center;
            justify-content: center;
            text-align: center;
            padding: 28px;
        }

        .loading-panel.active {
            display: flex;
        }

        .loader-box {
            width: min(520px, 100%);
        }

        .loader-icon {
            width: 72px;
            height: 72px;
            margin: 0 auto 18px;
            border-radius: 999px;
            border: 8px solid #dbeafe;
            border-top-color: #2563eb;
            animation: spin 0.9s linear infinite;
        }

        .loader-title {
            color: #1e3a8a;
            font-size: 24px;
            font-weight: 800;
            margin-bottom: 8px;
        }

        .loader-subtitle {
            color: #64748b;
            font-size: 14px;
            line-height: 1.5;
            margin-bottom: 18px;
        }

        .progress-track {
            width: 100%;
            height: 14px;
            background: #e5e7eb;
            border-radius: 999px;
            overflow: hidden;
            border: 1px solid #dbeafe;
        }

        .progress-bar {
            width: 0%;
            height: 100%;
            background: linear-gradient(135deg, #1e3a8a, #2563eb);
            border-radius: 999px;
            transition: width 0.35s ease;
        }

        .progress-text {
            margin-top: 10px;
            font-weight: 800;
            color: #1e3a8a;
            font-size: 18px;
        }

        .progress-note {
            color: #64748b;
            font-size: 13px;
            margin-top: 8px;
        }

        @keyframes spin {
            from { transform: rotate(0deg); }
            to { transform: rotate(360deg); }
        }

        @media(max-width: 900px) {
            .layout {
                grid-template-columns: 1fr;
            }

            .card {
                position: static;
            }

            .prompt-form {
                grid-template-columns: 1fr;
            }

            .update-btn {
                width: 100%;
            }
        }
    </style>
</head>

<body>
    <div class="container">
        <div class="header">
            <h1>Dynamic Blog-Generating Chatbot</h1>
        </div>

        <div class="layout">
            <div class="card">
                <h2>Generate Blog</h2>

                <form method="post" autocomplete="off" class="loading-form" data-loading-title="Generating your blog..." data-loading-subtitle="Please wait while the blog is generated.">
                    <input type="hidden" name="action" value="generate">

                    <label for="topic">Topic</label>
                    <input
                        id="topic"
                        name="topic"
                        placeholder="Example: AI trends"
                        required
                        autocomplete="off"
                    >

                    <label for="region">Target Region</label>
                    <input
                        id="region"
                        name="region"
                        placeholder="Example: India"
                        required
                        autocomplete="off"
                    >

                    <button class="generate-btn" type="submit">Generate Blog</button>
                </form>

                {% if blog_history %}
                    <div class="history-box">
                        <h3>Session History</h3>

                        {% for item in blog_history %}
                            <a
                                class="history-item {% if loop.index0 == selected %}active{% endif %}"
                                href="/?selected={{ loop.index0 }}"
                            >
                                {{ item.topic }} for {{ item.region }}
                            </a>
                        {% endfor %}
                    </div>
                {% endif %}
            </div>

            <div class="main-stack">
                <div class="blog-card">
                    {% with messages = get_flashed_messages(with_categories=true) %}
                        {% if messages %}
                            {% for category, message in messages %}
                                {% if category == "error" %}
                                    <div class="error">{{ message }}</div>
                                {% endif %}
                            {% endfor %}
                        {% endif %}
                    {% endwith %}

                    <div id="loading-panel" class="loading-panel" aria-live="polite" aria-hidden="true">
                        <div class="loader-box">
                            <div class="loader-icon"></div>
                            <div id="loader-title" class="loader-title">Generating your blog...</div>
                            <div id="loader-subtitle" class="loader-subtitle">Please wait while the request is completed.</div>
                            <div class="progress-track">
                                <div id="progress-bar" class="progress-bar"></div>
                            </div>
                            <div id="progress-text" class="progress-text">0%</div>
                            <div class="progress-note">Please do not refresh the page.</div>
                        </div>
                    </div>

                    {% if not selected_blog %}
                        <div class="empty">
                            <h2>No blog generated yet</h2>
                            <p>Your generated blog will appear here.</p>
                        </div>
                    {% else %}
                        <h2>Generated Blog</h2>

                        <iframe
                            class="blog-frame"
                            sandbox="allow-popups allow-popups-to-escape-sandbox"
                            srcdoc="{{ selected_blog.blog_html|e }}">
                        </iframe>
                    {% endif %}
                </div>

                {% if selected_blog %}
                    <div class="prompt-card">
                        <h2>Prompt</h2>

                        {% if selected_blog.chat_messages %}
                            <div class="chat-history">
                                {% for msg in selected_blog.chat_messages %}
                                    <div class="message {{ msg.role }}">
                                        <span class="role">{% if msg.role == 'user' %}You{% else %}Bot{% endif %}</span>
                                        {{ msg.content }}
                                        <span class="time">{{ msg.time }}</span>
                                    </div>
                                {% endfor %}
                            </div>
                        {% endif %}

                        <form class="prompt-form loading-form" method="post" autocomplete="off" data-loading-title="Updating your blog..." data-loading-subtitle="Please wait while the selected blog is updated.">
                            <input type="hidden" name="action" value="update">
                            <input type="hidden" name="selected" value="{{ selected }}">

                            <textarea
                                name="user_prompt"
                                placeholder="Type your update request here..."
                                required
                            ></textarea>

                            <button class="update-btn" type="submit">Update Blog</button>
                        </form>
                    </div>
                {% endif %}
            </div>
        </div>
    </div>

    <script>
        (function () {
            const forms = document.querySelectorAll(".loading-form");
            const loadingPanel = document.getElementById("loading-panel");
            const progressBar = document.getElementById("progress-bar");
            const progressText = document.getElementById("progress-text");
            const loaderTitle = document.getElementById("loader-title");
            const loaderSubtitle = document.getElementById("loader-subtitle");

            function startProgress(title, subtitle) {
                if (!loadingPanel || !progressBar || !progressText) {
                    return;
                }

                loaderTitle.textContent = title || "Processing...";
                loaderSubtitle.textContent = subtitle || "Please wait while the request is completed.";
                loadingPanel.classList.add("active");
                loadingPanel.setAttribute("aria-hidden", "false");

                let progress = 0;
                progressBar.style.width = "0%";
                progressText.textContent = "0%";

                window.setInterval(function () {
                    if (progress < 65) {
                        progress += Math.floor(Math.random() * 8) + 5;
                    } else if (progress < 88) {
                        progress += Math.floor(Math.random() * 4) + 2;
                    } else if (progress < 97) {
                        progress += 1;
                    }

                    if (progress > 97) {
                        progress = 97;
                    }

                    progressBar.style.width = progress + "%";
                    progressText.textContent = progress + "%";
                }, 550);
            }

            forms.forEach(function (form) {
                form.addEventListener("submit", function (event) {
                    if (!form.checkValidity()) {
                        return;
                    }

                    event.preventDefault();

                    if (form.dataset.submitting === "true") {
                        return;
                    }

                    form.dataset.submitting = "true";

                    const submitButton = form.querySelector("button[type='submit']");
                    if (submitButton) {
                        submitButton.disabled = true;
                        submitButton.textContent = submitButton.classList.contains("update-btn") ? "Updating..." : "Generating...";
                    }

                    startProgress(form.dataset.loadingTitle, form.dataset.loadingSubtitle);

                    window.setTimeout(function () {
                        form.submit();
                    }, 180);
                });
            });
        })();
    </script>
</body>
</html>
"""


@app.route("/", methods=["GET", "POST"])
def index():
    selected = request.args.get("selected", default=None, type=int)

    if request.method == "POST":
        action = request.form.get("action", "generate")

        if action == "generate":
            topic = request.form.get("topic", "").strip()
            region = request.form.get("region", "").strip()

            if not topic or not region:
                flash("Please enter both topic and target region.", "error")
            else:
                try:
                    blog_item = generate_new_blog(topic, region)
                    BLOG_HISTORY.append(blog_item)
                    selected = len(BLOG_HISTORY) - 1
                    return redirect(url_for("index", selected=selected))
                except Exception as e:
                    flash(f"Error: {e}", "error")

        elif action == "update":
            selected = request.form.get("selected", default=None, type=int)
            user_prompt = request.form.get("user_prompt", "").strip()

            if selected is None or selected < 0 or selected >= len(BLOG_HISTORY):
                flash("Please select a valid blog session before updating.", "error")
            elif not user_prompt:
                flash("Please enter an update prompt.", "error")
            else:
                try:
                    update_existing_blog(selected, user_prompt)
                    return redirect(url_for("index", selected=selected))
                except Exception as e:
                    flash(f"Error: {e}", "error")

    if BLOG_HISTORY:
        if selected is None or selected < 0 or selected >= len(BLOG_HISTORY):
            selected = len(BLOG_HISTORY) - 1
        selected_blog = BLOG_HISTORY[selected]
    else:
        selected = None
        selected_blog = None

    return render_template_string(
        HTML_PAGE,
        blog_history=BLOG_HISTORY,
        selected_blog=selected_blog,
        selected=selected,
    )


if __name__ == "__main__":
    app.run(debug=True)
