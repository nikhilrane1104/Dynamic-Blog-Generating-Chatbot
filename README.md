# Dynamic AI Blog Generator Chatbot

This project is a Flask-based AI blog generation chatbot that creates SEO and GEO optimized HTML blogs using Gemini API and Tavily web search.

## Features

- Generate complete HTML blog from topic and region
- GEO-focused web search using Tavily
- Gemini-based blog generation
- SEO structure with title, meta description, headings, image alt text, and references
- Update existing blog using follow-up prompts
- Blog history within current session
- Sanitized HTML rendering inside sandboxed iframe
- Fallback validation and repair if generated HTML is incomplete

## Tech Stack

- Python
- Flask
- Gemini API
- Tavily Search API
- HTML/CSS

## Project Structure

AI-Blog-Generator/
├── app.py
├── blog_generator.py
├── config.json
├── requirements.txt
├── README.md
└── screenshots/

## Setup Instructions

1. Clone the repository

git clone https://github.com/your-username/AI-Blog-Generator.git
cd AI-Blog-Generator

2. Create virtual environment

python -m venv venv

3. Activate virtual environment

For Windows:
venv\Scripts\activate

For Mac/Linux:
source venv/bin/activate

4. Install dependencies

pip install -r requirements.txt

5. Create config file

Copy config.example.json and rename it to config.json.

Add your own API keys:

{
  "gemini_api_key": "YOUR_GEMINI_API_KEY",
  "tavily_api_key": "YOUR_TAVILY_API_KEY",
  "gemini_api_url": "https://generativelanguage.googleapis.com/v1beta/models/gemini-3-flash-preview:generateContent"
}

6. Run the app

python app.py

7. Open in browser

http://127.0.0.1:5000


## Notes

This project uses in-memory session history only. Generated blogs are available during the running session and are not saved permanently to a database.
