ARG ROOT_TAG=v6-40-04
FROM registry.cern.ch/hs3-root/root-release:${ROOT_TAG}

# python3-jsonschema: the suite runner's one dependency; the base has no pip.
# libfftw3-dev: RooFFTConvPdf makes the interpreter include fftw3.h at run time.
RUN apt-get update \
 && apt-get install -y --no-install-recommends python3-jsonschema libfftw3-dev \
 && rm -rf /var/lib/apt/lists/*

ENV PYTHONPATH=/opt/hs3testsuite:${PYTHONPATH}

COPY ./roofit_backend.py /opt/hs3testsuite/hs3suite_backend.py

COPY ./generate-fixtures.sh /usr/local/bin/generate-fixtures
RUN chmod +x /usr/local/bin/generate-fixtures
