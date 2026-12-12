# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

Current version in `pyproject.toml`: 0.1.0 (no release has been published yet).

### Added

- A candidate-centred job search that runs as a conversation in Claude Code,
  driven by step skills (identify, intake, constraints, history, traits,
  reactions, preferences, sourcing, understanding, ranking, feedback,
  application, interview log), each closed by a checkpoint script.
- One dimension model (40+ dimensions, labelled in English, Spanish and
  Catalan) carried through questions, advert extraction with verbatim evidence,
  ranking, CV and letter, and interview preparation.
- Preferences turned into salary-equivalent weights through forced pairwise
  choices on real adverts.
- Job-board connectors with robots.txt checks that cannot fail open and a health
  check that tells `healthy`, `broken` and `inconclusive` apart; connectors
  install from `integral-connectors`.
- Candidate data kept outside the repository, in `$INTEGRAL_HOME` or the
  platform user-data directory.
- A plain-chat simulation prompt for use without Claude Code.
