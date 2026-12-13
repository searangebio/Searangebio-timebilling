# Security policy

searangebio-timebilling is a small, single-user, self-hosted app. You run it, so you are responsible for securing your deployment (see TERMS.md).

## Reporting a vulnerability

Please do **not** open a public issue for security problems. Email jason@searangebio.com with a description and steps to reproduce. This is a free, volunteer-run project: there is no guaranteed response time or bounty, but reports are appreciated and will be handled on a best-effort basis.

## Hardening checklist for self-hosters

- Use a long random `SECRET_KEY` and keep `BACKUP_KEY` in a password manager (without it, backups cannot be decrypted).
- Set `ALLOWED_EMAILS` to exactly the accounts that should sign in. Use `ALLOWED_DOMAIN` only if you trust everyone in that Google Workspace domain.
- Keep `COOKIE_SECURE` on (the default) and serve over HTTPS only.
- Store secrets with `fly secrets set` (or your platform's equivalent), never in `fly.toml`, `.env` committed to git, or issues.
- Mercury: use a Read Only token unless you really need push; a Read/Write token should be IP-allowlisted.
- Keep dependencies up to date (`pip list --outdated`) and redeploy.
- Test restoring a backup before you rely on it.
