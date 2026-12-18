# nanoflipper: the web server and its scheduler. No GROMACS in the image: simulations run on the lab machines,
# through Slurm, with the software of the lab registry. Built from the root of the repository:
#   docker compose -f deploy/compose.yaml build
FROM ubuntu:24.04

# The server reaches the machines with the SSH key of the service account: the user of the image carries its
# uid and gid, so that the files it writes on the shared storage belong to that account.
ARG NANOFLIPPER_UID=1000
ARG NANOFLIPPER_GID=1000

RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        python3 python3-venv ca-certificates openssh-client tini \
    && rm -rf /var/lib/apt/lists/* \
    && (userdel --remove ubuntu 2>/dev/null || true) \
    && groupadd --gid "${NANOFLIPPER_GID}" nanoflipper \
    && useradd --uid "${NANOFLIPPER_UID}" --gid "${NANOFLIPPER_GID}" --create-home --shell /bin/bash nanoflipper \
    && python3 -m venv /opt/nanoflipper/venv
ENV PATH=/opt/nanoflipper/venv/bin:$PATH

WORKDIR /opt/nanoflipper/src
COPY pyproject.toml README.md ./
COPY nanoflipper ./nanoflipper
RUN pip install --no-cache-dir . \
    && nanoflipper fetch-viewer --dest /opt/nanoflipper/viewer \
    && mkdir -p /var/lib/nanoflipper \
    && chown nanoflipper:nanoflipper /var/lib/nanoflipper

USER nanoflipper
WORKDIR /home/nanoflipper
ENV NANOFLIPPER_CONFIG=/etc/nanoflipper/config.toml \
    PYTHONUNBUFFERED=1
EXPOSE 39600
ENTRYPOINT ["tini", "--", "nanoflipper"]
CMD ["start"]
