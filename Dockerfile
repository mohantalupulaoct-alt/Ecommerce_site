# Base image: a tiny Linux with Python 3.13 already installed
FROM python:3.13-slim

# All following commands run inside this folder (created if missing)
WORKDIR /code

# 1) Copy ONLY the dependency list first, then install.
#    Docker caches each step, so this slow step re-runs only when requirements.txt changes.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# 2) Now copy our code (changes often, so it comes after the slow step)
COPY . .

# Documentation only: the app listens on 8000 inside the container
EXPOSE 8000

# The command that runs when a container starts.
# 0.0.0.0 = accept connections from outside the container (127.0.0.1 would only accept itself).
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
