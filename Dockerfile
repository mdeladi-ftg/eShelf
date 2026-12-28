FROM python:3.13-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY server.py etch.py screen.html LICENSE ./
RUN mkdir /state && chown nobody /state
ENV STATE_DIRECTORY=/state
USER nobody
EXPOSE 8400
CMD ["python", "-u", "server.py"]
