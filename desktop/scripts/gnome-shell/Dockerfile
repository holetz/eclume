# A GNOME Shell of one version, for desktop/scripts/gnome-shell/prove.sh. Each Fedora release carries
# one: 40 has GNOME 46, 41 has 47, 42 has 48, 43 has 49,
# 44 has 50 and 45 has 51.
ARG FEDORA
FROM registry.fedoraproject.org/fedora:${FEDORA}
RUN dnf -y install --setopt=install_weak_deps=False --nodocs \
      gnome-shell mesa-dri-drivers dbus-daemon python3-gobject gtk3 glib2 \
    && dnf clean all \
    && useradd --create-home --uid 1000 person
USER person
