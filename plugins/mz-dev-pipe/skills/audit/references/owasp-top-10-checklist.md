# OWASP Top 10:2025 — Audit Checklist

Find the relevant category and use its detection patterns to guide code and configuration review. Confirm that a candidate finding is reachable and that existing controls do not cover it. [OWASP Top 10:2025 category list and mapping](https://top10.owasp.org/2025/0x00_2025-Introduction/)

## Contents

- A01:2025 — Broken Access Control
- A02:2025 — Security Misconfiguration
- A03:2025 — Software Supply Chain Failures
- A04:2025 — Cryptographic Failures
- A05:2025 — Injection
- A06:2025 — Insecure Design
- A07:2025 — Authentication Failures
- A08:2025 — Software or Data Integrity Failures
- A09:2025 — Security Logging and Alerting Failures
- A10:2025 — Mishandling of Exceptional Conditions

## A01:2025 — Broken Access Control

**Definition**: Users or server-side requests can reach data, actions, or services outside their intended permissions. OWASP includes server-side request forgery (SSRF) in this category.

**Detection patterns**:

- Search for route handlers lacking an auth middleware: `(router\.(get|post|put|delete)|@(app|router)\.(route|get|post))` cross-referenced with missing `auth_required` / `@login_required` / `authenticate` decorators.
- Search for object IDs used directly from request without ownership check: `request.params.id`, `req.body.userId`, `params\["id"\]` followed by `.find_by_id` / `.get(` without a `user_id = current_user` filter.
- Search for role checks done on the client: `if (user.role === "admin")` in frontend code that controls UI but not server enforcement.
- Trace role, tenant, and ownership checks to authenticated claims. Review token verification under A07.
- Review credentialed CORS for reflected origins or overly broad origin allowlists.
- Trace user-supplied URLs in webhooks, importers, and previews to outbound HTTP clients. Check destination and scheme validation, address restrictions, and validation after redirects.

**Concrete examples**:

- `GET /api/users/{id}/orders` returns any user's orders when the caller supplies any id — missing `WHERE user_id = :current_user`.
- Admin panel gated by `if (role === "admin")` in React; the underlying API has no server-side check.
- Forced browsing: `/admin/config` returns 200 for unauthenticated callers because the middleware was only mounted on `/admin/users`.
- An image importer accepts arbitrary URLs and its worker has unrestricted network access to internal services.

**Remediation pointer**: Enforce deny-by-default access control on the server, including per-object and tenant checks. Constrain outbound fetches to approved schemes, destinations, and address ranges. Apply the same rules at each redirect and enforce network egress restrictions.

## A02:2025 — Security Misconfiguration

**Definition**: Software or infrastructure deploys with unsafe defaults, exposed administration interfaces, verbose errors, or overly broad permissions.

**Detection patterns**:

- Search for stack traces leaked to users: `DEBUG\s*=\s*True` in Django/Flask settings, `app\.use\(errorhandler\(` without production branch, `NODE_ENV` not pinned.
- Search for default credentials: `admin/admin`, `root/root`, `postgres/postgres` in config, compose files, init scripts.
- Search for exposed management endpoints: `/actuator`, `/metrics`, `/debug`, `/phpmyadmin`, `/.git/`, `/.env` with no auth.
- Search for permissive security headers: missing `Content-Security-Policy`, `X-Frame-Options`, `Strict-Transport-Security`, `X-Content-Type-Options`.
- Search for wildcard firewall/ingress: `0.0.0.0/0` in CloudFormation / Terraform / k8s NetworkPolicy, `allowAll: true`.

**Concrete examples**:

- Production API runs with `DEBUG=True`; 500s expose full Python tracebacks including paths and env vars.
- Kubernetes Ingress exposes `/prometheus` with no auth — attacker scrapes metrics and identifies internal hostnames.
- S3 bucket policy `Principal: "*"` with `Action: s3:GetObject` — intended for a few files, applies to all.

**Remediation pointer**: infrastructure-as-code with secure defaults, periodic config audits (CIS Benchmarks, ScoutSuite, Prowler), strict CSP and HSTS, disabled debug in prod, locked-down admin interfaces.

## A03:2025 — Software Supply Chain Failures

**Definition**: Weaknesses in the dependencies, source repositories, build infrastructure, registries, or release process that deliver software.

**Detection patterns**:

- Review manifests, lockfiles, and container base images for vulnerable, unsupported, unmaintained, or mutable components. Cross-check the resolved version against maintainer advisories and support policies. Use the project's software composition analysis tools, such as `npm audit`, `pip-audit`, `cargo audit`, or `govulncheck`.
- Inspect registry settings, lockfiles, and CI install steps for untrusted sources, missing integrity checks, and mutable action or image references. In GitHub Actions, check third-party `uses:` references for immutable commit pins.
- Review who can change release workflows and publish artifacts. Check workflow `permissions:`, protected branches and environments, release approvals, and use of short-lived publishing credentials where supported.
- Check whether the SBOM inventories the components of the released artifact, including transitive dependencies. Trace it to the associated release and artifact digest.
- Find the verification step that runs before deployment or installation. Check that it verifies the provenance signature and artifact digest against the expected builder, source repository, and release inputs.

**Concrete examples**:

- Production builds still depend on an unsupported base image selected through a mutable tag.
- A release job executes an unpinned third-party action with package-publish permission.
- CI attaches provenance to a release artifact, but the deployment job accepts artifacts without checking their origin.

**Remediation pointer**: Maintain an artifact-specific SBOM and monitor component advisories. Pin and review build inputs, restrict release permissions, and enforce provenance verification when consuming artifacts. See [OWASP A03](https://top10.owasp.org/2025/A03_2025-Software_Supply_Chain_Failures/) and [SLSA artifact verification](https://slsa.dev/spec/v1.2/verifying-artifacts).

## A04:2025 — Cryptographic Failures

**Definition**: Sensitive data exposed through missing/weak/misconfigured crypto — in transit, at rest, or in memory.

**Detection patterns**:

- Search for weak algorithms: `MD5`, `SHA1`, `DES`, `RC4`, `Blowfish`, `md5\(`, `hashlib\.sha1`, `CryptoJS\.MD5`, `createHash\(["']md5["']\)`.
- Search for hardcoded keys/IVs: `AES_KEY\s*=\s*["'][A-Za-z0-9+/=]{16,}`, `iv\s*=\s*b?["'][^"']+["']`, `password\s*=\s*["'][^"']+["']` in non-test paths.
- Search for non-HTTPS endpoints in config: `http://` in production config files, `verify=False` on `requests.get`, `rejectUnauthorized: false` on Node TLS.
- Search for password hashes without salt/work factor: `hashlib\.sha256\(password`, `crypto\.createHash\(["']sha256["']\)\.update\(password`, or bcrypt with work factor \<10.
- Search for secrets in logs: `logger\.(debug|info).*password`, `console\.log.*token`, `print.*api_key`.

**Concrete examples**:

- `User.password = hashlib.md5(plain).hexdigest()` — MD5 for password storage, no salt, no work factor.
- TLS disabled for internal service-to-service calls because "we're inside the VPC" — MITM inside the VPC is still a vulnerability class.
- AES-CBC with a fixed IV reused across messages — enables IV-reuse plaintext recovery.

**Remediation pointer**: bcrypt/argon2/scrypt for passwords with cost ≥12, AES-GCM with random IV per message, TLS 1.2+ enforced everywhere, secrets from vault not config files.

## A05:2025 — Injection

**Definition**: Untrusted data is interpreted as code/commands — SQL, NoSQL, OS command, LDAP, XPath, ORM, expression languages, template engines.

**Detection patterns**:

- Search for string concatenation into SQL: `["']SELECT.*["']\s*\+`, `f["']SELECT.*\{`, `execute\([^,]+\+`, `\.raw\(.*\$\{`.
- Search for `exec`/`system`/`shell`: `os\.system\(`, `subprocess\..*shell=True`, `child_process\.exec\(`, `Runtime\.exec\(` with any variable input.
- Search for `eval`: `\beval\(`, `Function\(`, `setTimeout\([^,]*["']`, `document\.write\(`.
- Search for template-engine misuse: `render\(.*\+\s*user`, `Template\(.*\+`, Jinja `{% raw %}` around user input.
- Search for unsanitized LDAP/XPath: `ldap_search\(.*\+`, `xpath\(.*\+`, `evaluate\(.*\+`.
- Search for HTTP header injection: `redirect\(` / `Location:` headers built from request data.

**Concrete examples**:

- `cursor.execute(f"SELECT * FROM users WHERE name = '{name}'")` — classic SQL injection, not parameterized.
- `os.system(f"convert {user_file} output.png")` — shell metacharacter injection via filename.
- Express `res.send('<h1>' + req.query.name + '</h1>')` — reflected XSS.

**Remediation pointer**: parameterized queries always, shell execution with `args` array not `shell=True`, contextual output encoding (HTML/JS/URL), allow-list validation at boundaries.

## A06:2025 — Insecure Design

**Definition**: Missing or ineffective control *by design* — not a bug, but a missing threat model. Can't be patched after the fact.

**Detection patterns**:

- Search for missing rate limits on auth endpoints: `login`, `reset-password`, `signup` routes without `rate_limit` / `throttle` middleware.
- Search for password reset flows with predictable tokens: `Math\.random\(`, `random\.randint\(`, timestamp-based tokens in `reset_token =`.
- Search for business logic that trusts client-computed totals: `amount = req.body.total`, `price = request.json\["price"\]`.
- Search for TOCTOU races: `if (file.exists()) { ... file.read() }` without lock; `if (balance >= amount) { balance -= amount }` without transaction.
- Search for missing CAPTCHA/MFA on sensitive actions: password reset, money transfer, account deletion.

**Concrete examples**:

- Password reset flow emits a link containing a 6-digit code with no rate limit — brute-forceable in minutes.
- Shopping cart uses client-supplied `price` field; attacker edits request to pay $0.
- Money transfer endpoint reads-balance then writes-new-balance without row lock — double-spend via concurrent requests.

**Remediation pointer**: threat model before implementation, use secure design patterns (Defense-in-Depth, Fail Secure, Least Privilege), reference an ASVS checklist during spec review, cost/frequency limits on expensive actions.

## A07:2025 — Authentication Failures

**Definition**: Weaknesses in identity proofing, session management, credential recovery — covers broken login flows and session hijacking.

**Detection patterns**:

- Search for sessions that never expire: `expires: null`, `maxAge: Infinity`, `session_lifetime = 0`.
- Search for session IDs passed in URLs: `?sessionid=`, `?jwt=`.
- Search for missing lockout / rate limit on login: `def login(` with no rate_limit decorator, no failed-attempt counter.
- Search for weak password policy: `min_length < 8`, no complexity check, no breach-list check (haveibeenpwned API).
- Inspect JWT library settings for signature verification and a configured set of allowed algorithms. Confirm issuer and audience checks where applicable.
- Search for custom password hashing: `sha256(password + salt)` — should use bcrypt/argon2.

**Concrete examples**:

- Login endpoint accepts unlimited attempts → credential stuffing wipes out the account base.
- A service reads token claims with signature verification disabled and treats those claims as an authenticated identity.
- Session cookie lacks `Secure`, `HttpOnly`, `SameSite=Lax` → XSS theft, MITM, CSRF.

**Remediation pointer**: MFA for privileged accounts, rate limiting + lockout on login, bcrypt/argon2 with pepper, session cookie flags, JWT algorithm pinning, OAuth2/OIDC over custom auth.

## A08:2025 — Software or Data Integrity Failures

**Definition**: An application trusts software or data crossing a boundary without verifying its integrity or authenticity. Review the wider build and distribution process under A03.

**Detection patterns**:

- Trace untrusted input into deserializers such as `pickle.loads(`, `ObjectInputStream.readObject(`, `Marshal.load(`, and `unserialize(`. For YAML, check which loader is selected by `yaml.load(`.
- Trace runtime plugin and update downloads to the installation or execution step. Look for signature checks or expected digests from a trusted source before the content is used.
- Review webhook and other authenticated message handlers for verification before parsing data or performing privileged side effects.

**Concrete examples**:

- A worker deserializes externally submitted task payloads using `pickle.loads`.
- An updater checks the transport connection and installs an executable without verifying its signature.

**Remediation pointer**: Use data-only formats with schema validation for untrusted inputs. Verify signed software and authenticated messages at the point of use.

## A09:2025 — Security Logging and Alerting Failures

**Definition**: Security events are missing, hard to investigate, or fail to trigger a response.

**Detection patterns**:

- Trace `login`, `password_reset`, `role_change`, and authorization denials to a structured audit event with enough context to investigate.
- Check whether security events reach the configured collector, are retained according to the project's policy, and can be correlated across services.
- Inspect alert rules and routing for repeated authentication failures, permission changes, and anomalous access. Check for a documented responder and evidence that a test event reaches them.
- Review audit payloads for credentials, tokens, or unnecessary personal data.

**Concrete examples**:

- Privilege changes are logged locally, but the central audit collector never receives them.
- Repeated login failures reach the collector, but no alert is routed to the team that handles account abuse.

**Remediation pointer**: Centralize structured security events, protect them from alteration, redact sensitive fields, and verify alert delivery with a benign test event.

## A10:2025 — Mishandling of Exceptional Conditions

**Definition**: Failures, invalid inputs, or unavailable dependencies leave an application in an unsafe state, expose internal details, or exhaust resources.

**Detection patterns**:

- Trace authorization and verification failures through exception handlers and fallbacks. Check that a timeout, missing decision, or exception denies the sensitive operation.
- Review empty or broad handlers such as `except Exception`, `catch (Exception e)`, and discarded promise rejections. Confirm their callers receive an appropriate failure and that diagnostics are available.
- Inspect transactions and resource ownership for rollback and cleanup after partial failures. Check timeouts and retry bounds on failing dependencies.
- Check that error responses omit stack traces and secrets while retaining enough diagnostic context in protected logs.

**Concrete examples**:

- A policy-service timeout is converted to an allow decision.
- A write commits after one step fails, leaving linked records inconsistent.

**Remediation pointer**: Fail closed at security boundaries, handle expected failures where their effects are known, and verify rollback and cleanup with controlled failure tests. See [OWASP A10](https://top10.owasp.org/2025/A10_2025-Mishandling_of_Exceptional_Conditions/).
