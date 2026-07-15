# GuateCompras Scraper — camoufox (stealth Firefox) needs a full set of
# system libraries, so we start from the full python image (not slim).
FROM python:3.11-bookworm

# System libraries required by Firefox / camoufox to run headless
RUN apt-get update && apt-get install -y --no-install-recommends \
    libgtk-3-0 \
    libx11-xcb1 \
    libasound2 \
    libdbus-glib-1-2 \
    libxt6 \
    libxcomposite1 \
    libxdamage1 \
    libxrandr2 \
    libgbm1 \
    libpango-1.0-0 \
    libcairo2 \
    libatk1.0-0 \
    libatk-bridge2.0-0 \
    libepoxy0 \
    libnss3 \
    libxfixes3 \
    libxcursor1 \
    libxi6 \
    libxtst6 \
    fonts-liberation \
    ca-certificates \
    wget \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Install Python deps first (better build caching)
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Download the patched camoufox Firefox build into the image
RUN python -m camoufox fetch

# Copy the application code
COPY . .

EXPOSE 5000

CMD ["python", "final12.py"]
