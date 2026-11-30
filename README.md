## How to Run the Application

1. Install Python.
2. Install the required packages:

   pip install flask python-dotenv cryptography

3. Create a .env file in the project folder
   containing a unique SECRET_KEY.
   This file should not be uploaded to GitHub.

4. Make sure SecureProgramming.db is in
   the project folder.

5. Run the application:

   python app.py

6. 6. Open https://127.0.0.1:5000 in a browser. For the local class demo, Flask generates a temporary self-signed certificate each time the gallery starts.

## Security Features

- Secure password hashing
- Role-based access control
- Administrator user role management
- Audit logging
- Parameterized database queries
- Secret key stored in an environment file
- Flask debug mode disabled

# Project Purpose
Create a secure art gallery with admin, guest, employee, and not signed in guest functionality. 

# Team Members
Danielle Clason and Melanie Waddle

# Technology Stack
Python, Flask, SQLite

# Architecure 

HTML -> FLASK -> SQLite DB

# SecureProgramming
Repository for BIBIFI


how to run: in terminal type 'python3 app.py' and open link that it gives you

