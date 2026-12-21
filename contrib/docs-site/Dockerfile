# The documentation site, probe.espilon.net, as a static container: mkdocs builds it, nginx serves
# it on port 8009. Build from the repository root (the context needs mkdocs.yml, docs/,
# CHANGELOG.md, contrib/docs-site/overrides/, contrib/docs-site/hooks/ and
# src/espilon_probe/__init__.py):
#
#   docker build -f contrib/docs-site/Dockerfile -t espilon/probe-docs:<version> .
#   docker run --rm -p 127.0.0.1:8009:8009 espilon/probe-docs:<version>
#
# The vhost and its TLS certificate live on the host's reverse proxy, not here. Base images are
# pinned by digest (the tag they were read from is in the comment): a moved tag cannot change the
# image.

# python:3.12-slim
FROM python:3.12-slim@sha256:b18b261e1b4974b4f321451ad5251ded85abb22c2b8b262da527dda1d031ab30 AS build
WORKDIR /src
COPY docs/requirements.txt docs/requirements.txt
RUN pip install --no-cache-dir --require-hashes -r docs/requirements.txt
COPY mkdocs.yml CHANGELOG.md ./
COPY docs/ docs/
# The Espilon header, drawer and footer templates (mkdocs.yml, theme.custom_dir).
COPY contrib/docs-site/overrides/ contrib/docs-site/overrides/
# The build hook that keeps one 404 page per language (mkdocs.yml, hooks).
COPY contrib/docs-site/hooks/ contrib/docs-site/hooks/
# The package version the footer shows (hooks/probe_version.py reads this one line).
COPY src/espilon_probe/__init__.py src/espilon_probe/__init__.py
# --strict: the image is never built from a site with a broken link or a page missing from the nav.
RUN NO_MKDOCS_2_WARNING=1 mkdocs build --strict --site-dir /site

# nginx:alpine
FROM nginx:alpine@sha256:785835ea65db4bba6f021acc0f3be91b0fef76a53fe41f8588c6698d2aed0606
COPY contrib/docs-site/nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /site /usr/share/nginx/html
EXPOSE 8009
HEALTHCHECK --interval=30s --timeout=3s --retries=3 \
  CMD wget --quiet --tries=1 --spider http://127.0.0.1:8009/ || exit 1
CMD ["nginx", "-g", "daemon off;"]
