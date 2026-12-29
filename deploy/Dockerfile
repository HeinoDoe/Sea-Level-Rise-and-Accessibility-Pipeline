# The Python map server of the atlas (python -m slr.cli atlas) as a Docker image.
# The image contains only the code and the settings. The model results are not copied into it, they
# are connected when it starts (see docker-compose.yml).
FROM condaforge/miniforge3:latest

COPY deploy/environment.yml /tmp/environment.yml
# The Python packages get their own environment.
RUN mamba env create -p /opt/atlas -f /tmp/environment.yml && mamba clean -afy
ENV PATH=/opt/atlas/bin:$PATH

WORKDIR /app
COPY pyproject.toml ./
COPY config ./config
COPY src ./src
# The code expects outputs/ and data/ in /app.
ENV PYTHONPATH=/app/src PYTHONUNBUFFERED=1

EXPOSE 8766
CMD ["python", "-m", "slr.cli", "atlas", "--group", "northern_germany", "--no-browser", "--host", "0.0.0.0"]
