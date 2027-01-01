FROM python:3.13-slim
WORKDIR /app
COPY flight_tracking ./flight_tracking
RUN useradd --uid 1000 tracker && install -d -o tracker -g tracker /data
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
USER tracker
VOLUME /data
EXPOSE 8090
HEALTHCHECK --interval=1m --timeout=10s --start-period=30s CMD ["python", "-m", "flight_tracking", "health"]
ENTRYPOINT ["python", "-m", "flight_tracking"]
CMD ["serve"]
