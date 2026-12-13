# FindIt AI — Lost & Found

## Features
- SQLite database for reports, notifications, users, chatbot messages, feedback and activity logs.
- Lost/found report creation with photo upload (5 MB max).
- Rule-based smart matching and possible-match notifications.
- FindIt AI Assistant chatbot with live database-aware answers.
- Search API, notification read state, returned status and CSV report export.

## Run on Windows
1. Open CMD in the folder containing `app.py`.
2. Install dependencies:
   `python -m pip install -r requirements.txt`
3. Start:
   `python app.py`
4. Open `http://127.0.0.1:5000` in Chrome.

The chatbot works locally without an API key. It is an intent/keyword-based assistant, not a trained vision model. The current matching engine also does not perform image recognition; it uses report details and photo availability.
