"""The Coppr Cloud sign-in page, served from the plugin's loopback port during "Sign in with Coppr".

A verbatim copy of the Coppr engine's ``apps/desktop/public/copper-auth.html`` (the page ``copper login``
serves; engine commit 3ba47833e). In its loopback mode (``/?cli=1&state=...`` on 127.0.0.1) the page signs
in against Coppr Cloud in the browser (email and password, or Google with PKCE) and posts the session to
``/callback`` on the same origin with the plugin's state, so tokens never appear in a URL, a redirect or the
browser's history. ``auth.sign_in_page`` adapts its loopback-mode wording from "terminal" to KiCad when it is
served. Keep it in step with the engine's page; do not edit it here.
"""

PAGE = r"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <meta name="color-scheme" content="light" />
  <meta name="theme-color" content="#ffffff" />
  <meta name="robots" content="noindex" />
  <title>Sign in — Coppr</title>
  <link rel="preconnect" href="https://fonts.googleapis.com" />
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin />
  <link href="https://fonts.googleapis.com/css2?family=Fraunces:opsz,wght@9..144,400&family=Source+Serif+4:ital,opsz,wght@0,8..60,300..600;1,8..60,300..600&family=DM+Mono:wght@400;500&family=Inter:wght@400..600&family=JetBrains+Mono:wght@400;500&display=swap" rel="stylesheet" />
  <style>
    :root{
      color-scheme:light;
      --paper:#ffffff;--paper-2:#faf8f4;--paper-3:#f3f0ea;--card:#ffffff;
      --rule:#e4ded5;--rule-2:#efebe5;--rule-strong:#cfc6ba;
      --ink:#111111;--body:#3f3a35;--muted:#6e685f;
      --cu:#b06a36;--cu-deep:#8c4626;--cu-tint:#fbf1e8;--cu-line:#e9cdb5;
      --frame:#111111;--on-ink:#ffffff;
      --ok:#2f6b4a;--bad:#9e1f3a;
      --ring:rgba(176,106,54,.22);
      --shadow-sheet:0 1px 2px rgba(17,17,17,.04),0 22px 44px -26px rgba(70,45,20,.2),0 70px 120px -60px rgba(70,45,20,.22);
      --serif:"Source Serif 4",Georgia,"Times New Roman",serif;--wordmark:"Fraunces",Georgia,"Times New Roman",serif;
      --sans:"Inter",system-ui,-apple-system,"Segoe UI",sans-serif;
      --mono:"JetBrains Mono",ui-monospace,SFMono-Regular,Menlo,monospace;
      --body-font:"DM Mono",ui-monospace,monospace;
    }
    *,*::before,*::after{box-sizing:border-box;margin:0;padding:0}
    html{-webkit-text-size-adjust:100%}
    body{min-height:100vh;background:var(--paper);color:var(--body);font:400 15px/1.6 var(--body-font);-webkit-font-smoothing:antialiased;text-rendering:optimizeLegibility;overflow-x:hidden}
    img{display:block;max-width:100%}
    ::selection{background:var(--cu-tint);color:var(--ink)}
    :focus-visible{outline:2px solid var(--cu);outline-offset:3px}
    .mono{font:500 10.5px/1.3 var(--mono);letter-spacing:.16em;text-transform:uppercase;color:var(--muted)}
    .eb{display:flex;align-items:center;gap:12px;font:500 11px/1 var(--mono);letter-spacing:.18em;text-transform:uppercase;color:var(--cu-deep)}
    .eb::before{content:"";width:28px;height:1px;background:currentColor;flex:none}
    h1{font-family:var(--serif);font-weight:380;font-variation-settings:"opsz" 28;color:var(--ink);letter-spacing:-.022em;line-height:1;overflow-wrap:break-word}
    h1 em{font-style:italic;font-weight:300;color:var(--cu);letter-spacing:-.012em}
    .lead{color:var(--body);overflow-wrap:break-word;text-wrap:pretty}

    /* fields */
    .field{display:grid;gap:9px}
    .field+.field{margin-top:18px}
    .field label{font:500 10.5px/1.2 var(--mono);letter-spacing:.16em;text-transform:uppercase;color:var(--muted)}
    .field input{appearance:none;-webkit-appearance:none;width:100%;height:48px;padding:0 14px;border:1px solid var(--rule);border-radius:2px;background:var(--card);color:var(--ink);font:400 15px/1 var(--sans);outline:none;transition:border-color .15s,box-shadow .15s}
    .field input::placeholder{color:var(--muted);opacity:.8}
    .field input:hover{border-color:var(--rule-strong)}
    .field input:focus{border-color:var(--cu);box-shadow:0 0 0 1px var(--cu),0 0 0 5px var(--ring)}

    /* buttons */
    .actions{display:flex;flex-direction:column;align-items:center;gap:18px;margin-top:26px}
    .btn{appearance:none;display:flex;align-items:center;justify-content:center;gap:12px;width:100%;height:50px;padding:0 22px;border:1px solid var(--ink);border-radius:2px;background:var(--ink);color:var(--on-ink);font:500 15px/1 var(--sans);letter-spacing:.005em;cursor:pointer;transition:background-color .2s,border-color .2s,color .2s}
    .btn::after{content:"\2192";font:400 15px/1 var(--mono);transition:transform .2s}
    .btn:hover:not(:disabled){background:var(--cu-deep);border-color:var(--cu-deep)}
    .btn:hover:not(:disabled)::after{transform:translateX(3px)}
    .btn:disabled{opacity:.55;cursor:progress}
    .btn:focus-visible{outline:2px solid var(--cu);outline-offset:3px}
    .tl{appearance:none;background:none;border:0;border-bottom:1px solid var(--rule-strong);padding:4px 0 5px;font:500 11.5px/1.2 var(--mono);letter-spacing:.14em;text-transform:uppercase;color:var(--ink);cursor:pointer;text-align:center;max-width:100%;transition:color .2s,border-color .2s}
    .tl:hover:not(:disabled){color:var(--cu-deep);border-color:var(--cu)}
    .tl:disabled{opacity:.5;cursor:default}
    .btn-google{appearance:none;display:flex;align-items:center;justify-content:center;gap:12px;width:100%;height:50px;padding:0 20px;border:1px solid var(--rule-strong);border-radius:2px;background:var(--card);color:var(--ink);font:500 15px/1 var(--sans);letter-spacing:.005em;cursor:pointer;transition:background-color .2s,border-color .2s,color .2s}
    .btn-google:hover:not(:disabled){background:var(--paper-2);border-color:var(--cu)}
    .btn-google:disabled{opacity:.55;cursor:progress}
    .btn-google svg{width:18px;height:18px;flex:none}
    .or-row{display:flex;align-items:center;gap:12px;margin:20px 0;font:500 10px/1 var(--mono);letter-spacing:.16em;text-transform:uppercase;color:var(--muted)}
    .or-row::before,.or-row::after{content:"";flex:1;height:1px;background:var(--rule)}
    .alt-links{display:flex;flex-wrap:wrap;justify-content:center;gap:14px 22px}
    .foot a{color:inherit;text-decoration:none;border-bottom:1px solid transparent;transition:color .2s,border-color .2s}
    .foot a:hover{color:var(--cu-deep);border-color:var(--cu)}
    .foot-meta{display:flex;flex-wrap:wrap;gap:8px 16px;align-items:center}

    /* message: always reserves two lines, sits below the buttons, wraps anywhere */
    .msg{position:relative;margin-top:20px;min-height:44px;font:400 13.5px/1.55 var(--body-font);color:var(--muted);overflow-wrap:anywhere;word-break:break-word}
    .msg:not(:empty){padding:10px 14px 11px 38px;border:1px solid var(--rule);border-radius:3px;background:var(--paper-2)}
    .msg:not(:empty)::before{content:"";position:absolute;left:13px;top:12px;width:16px;height:16px;box-sizing:border-box;border-radius:50%;border:1.5px solid var(--rule-strong);border-top-color:var(--cu);animation:msgspin .9s linear infinite}
    .msg.ok:not(:empty),.msg.error:not(:empty){animation:msgin .18s ease-out}
    .msg.ok{color:#1d4a32}
    .msg.ok:not(:empty){background:#f1f7f3;border-color:rgba(47,107,74,.22)}
    .msg.ok:not(:empty)::before{border-color:#2f6b4a;animation:none}
    .msg.ok:not(:empty)::after{content:"";position:absolute;left:19px;top:16px;width:4px;height:7px;border:solid #2f6b4a;border-width:0 1.6px 1.6px 0;transform:rotate(45deg)}
    .msg.error{color:#5f1a28}
    .msg.error:not(:empty){background:#fdf4f4;border-color:rgba(158,31,58,.2)}
    .msg.error:not(:empty)::before{content:"!";border-color:#9e1f3a;animation:none;display:grid;place-items:center;font:700 10.5px/1 var(--sans);color:#9e1f3a;box-sizing:border-box}
    @keyframes msgspin{to{transform:rotate(360deg)}}
    @keyframes msgin{from{opacity:0;transform:translateY(-2px)}to{opacity:1;transform:none}}
    @media (prefers-reduced-motion:reduce){.msg:not(:empty)::before,.msg.ok:not(:empty),.msg.error:not(:empty){animation:none}}

    /* session ready */
    .done{display:none}
    .done.visible{display:block}
    .done-head{display:flex;align-items:center;gap:12px;margin-bottom:18px}
    .stamp{flex:none;width:30px;height:30px;border:1px solid var(--cu);border-radius:50%;display:grid;place-items:center;color:var(--cu-deep)}
    .stamp svg{width:14px;height:14px}
    .done h2{font:400 28px/1.1 var(--serif);font-variation-settings:"opsz" 28;letter-spacing:-.015em;color:var(--ink);margin-bottom:10px;overflow-wrap:break-word}
    .done p{font-size:14.5px;line-height:1.6;color:var(--body);overflow-wrap:anywhere;margin-bottom:22px}
    /* once the session is ready the form steps aside; the status line stays for screen readers */
    .panel:has(.done.visible) .form,.panel:has(.done.visible) .panel-head{display:none}
    .panel:has(.done.visible) .msg{position:absolute;width:1px;height:1px;min-height:0;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap;border:0;padding:0;margin:0}

    .vh{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap}
    @media (max-width:480px){.field input{font-size:16px}}
    @media (prefers-reduced-motion:reduce){*{transition-duration:.01ms!important}}
    /* ---- Direction B: the plate (editorial left, the form drawn as a part on the right) ---- */
    body{display:flex;flex-direction:column}
    .wrap{width:100%;max-width:1240px;margin:0 auto;padding:0 40px}
    .nav .wrap{display:flex;align-items:center;height:68px;gap:14px}
    .brand{display:flex;align-items:center;gap:10px}
    .brand img{width:22px;height:auto}
    .brand .word{font:400 22px/1 var(--wordmark);font-variation-settings:"opsz" 36;letter-spacing:-.01em;color:var(--ink)}
    .nav .sec{padding-left:14px;border-left:1px solid var(--rule);height:20px;display:flex;align-items:center}
    .hero{position:relative;flex:1 0 auto;display:flex;align-items:flex-start;padding:clamp(28px,6vh,80px) 0 clamp(40px,7vh,96px);overflow:hidden}
    .hero::before{content:"";position:absolute;inset:0;background:radial-gradient(ellipse 50% 62% at 76% 48%,rgba(251,241,232,.95),rgba(251,241,232,0) 70%);pointer-events:none}
    .hero .wrap{position:relative;display:grid;grid-template-columns:minmax(0,1.08fr) minmax(0,.92fr);gap:clamp(40px,6vw,104px);align-items:start}
    .copy{padding-top:clamp(24px,4vh,48px)}
    .facts{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1.6fr);gap:0;margin-top:40px;max-width:32em;border-top:1px solid var(--ink)}
    .facts div{padding:12px 16px 14px 0;min-width:0}
    .facts div+div{padding-left:16px;border-left:1px solid var(--rule)}
    .facts dt{font:500 9px/1 var(--mono);letter-spacing:.16em;text-transform:uppercase;color:var(--muted);margin-bottom:8px}
    .facts dd{font:500 12px/1.4 var(--mono);letter-spacing:.04em;color:var(--ink);overflow-wrap:anywhere}
    .copy h1{font-size:clamp(56px,7.2vw,112px);line-height:.96;margin:26px 0 28px}
    .copy .lead{font-size:19px;line-height:1.55;max-width:26em}
    .tag{margin-top:30px;max-width:30em;font:400 italic 20px/1.35 var(--serif);font-variation-settings:"opsz" 28;letter-spacing:-.005em;color:var(--body)}
    /* the sheet */
    .sheet{position:relative;background:var(--card);border:1px solid var(--frame);padding:10px;box-shadow:var(--shadow-sheet)}
    .sheet-in{position:relative;border:1px solid var(--frame);padding:58px clamp(22px,3vw,40px) 0}
    .tick{position:absolute;background:var(--frame)}
    .tick.t{top:-1px;width:1px;height:6px}.tick.l{left:-1px;height:1px;width:6px}
    .zn{position:absolute;font:500 8.5px/1 var(--mono);letter-spacing:.1em;color:var(--muted)}
    .zn.t{top:-10px;transform:translate(-50%,-50%)}.zn.l{left:-10px;transform:translate(-50%,-50%)}
    .dim{position:absolute;left:clamp(22px,3vw,40px);right:clamp(22px,3vw,40px);top:22px;height:12px;border-left:1px solid var(--frame);border-right:1px solid var(--frame);font:500 9px/1 var(--mono);letter-spacing:.12em;color:var(--ink)}
    .dim::before{content:"";position:absolute;left:0;right:0;top:50%;border-top:1px solid var(--frame)}
    .dim span{position:absolute;left:50%;top:50%;transform:translate(-50%,-50%);background:var(--card);padding:0 8px;white-space:nowrap;text-transform:uppercase}
    .panel{position:relative;padding-bottom:6px}
    .tblock{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:1px;background:var(--frame);border-top:1px solid var(--frame);margin:24px calc(-1 * clamp(22px,3vw,40px)) 0}
    .tblock>div{background:var(--card);padding:9px 12px 11px;min-width:0}
    .tblock .k{display:block;font:500 8px/1 var(--mono);letter-spacing:.16em;text-transform:uppercase;color:var(--muted);margin-bottom:7px}
    .tblock .v{display:block;font:500 11.5px/1.3 var(--mono);letter-spacing:.04em;color:var(--ink);overflow-wrap:anywhere}
    .tblock .note{grid-column:span 3}
    .tblock .note .v{font:400 13px/1.5 var(--body-font);letter-spacing:0;color:var(--body)}
    .tblock .hl{background:var(--cu-tint)}
    .tblock .hl .v{color:var(--cu-deep)}
    .foot .wrap{display:flex;flex-wrap:wrap;justify-content:space-between;gap:8px 24px;padding-top:18px;padding-bottom:22px;border-top:1px solid var(--rule)}
    @media (min-width:1800px){.wrap{max-width:1480px}}
    @media (max-width:960px){
      .hero .wrap{grid-template-columns:minmax(0,1fr);gap:44px}
      .copy h1{font-size:clamp(52px,12vw,80px)}
      .tag,.facts{display:none}
      .hero::before{background:radial-gradient(ellipse 90% 40% at 50% 72%,rgba(251,241,232,.95),rgba(251,241,232,0) 70%)}
    }
    @media (max-width:640px){
      .wrap{padding:0 18px}
      .hero{padding-top:28px}
      .copy h1{margin:18px 0 16px}
      .copy .lead{font-size:16.5px}
      .sheet{padding:6px}
      .zn,.tick{display:none}
      .sheet-in{padding-top:50px}
    }
  </style>
</head>
<body>
  <header class="nav">
    <div class="wrap">
      <span class="brand"><img src="data:image/webp;base64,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" width="22" height="25" alt="" /><span class="word">Coppr</span></span>
      <span class="sec mono">Account</span>
    </div>
  </header>

  <main class="hero">
    <div class="wrap">
      <section class="copy">
        <div class="eb" id="eyebrow">Account</div>
        <h1 id="title">Sign <em>in.</em></h1>
        <p class="lead" id="lead">Continue here, then return to the Coppr desktop app.</p>
        <!-- Kept for the sign-in script, which fills it in CLI mode; not shown on the page. -->
        <div class="vh" id="handoffItem"></div>
        <dl class="facts">
          <div><dt>Account</dt><dd>Coppr Cloud</dd></div>
          <div><dt>Used by</dt><dd>Coppr desktop · Coppr CLI</dd></div>
        </dl>
        <p class="tag" id="cta">Your next board starts with a sentence.</p>
      </section>

      <figure class="sheet">
        <div class="sheet-in">
          <span class="tick t" style="left:25%"></span><span class="tick t" style="left:50%"></span><span class="tick t" style="left:75%"></span>
          <span class="zn t" style="left:12.5%">1</span><span class="zn t" style="left:37.5%">2</span><span class="zn t" style="left:62.5%">3</span><span class="zn t" style="left:87.5%">4</span>
          <span class="tick l" style="top:50%"></span>
          <span class="zn l" style="top:25%">A</span><span class="zn l" style="top:75%">B</span>
          <div class="dim" aria-hidden="true"><span>Coppr Cloud · account</span></div>
          <section class="panel" aria-label="Account">
        <div class="form">
          <div id="oauthBlock">
            <button class="btn-google" id="googleBtn" type="button">
              <svg viewBox="0 0 18 18" aria-hidden="true">
                <path fill="#4285F4" d="M17.64 9.2c0-.64-.06-1.25-.16-1.84H9v3.48h4.84a4.14 4.14 0 0 1-1.8 2.72v2.26h2.92c1.7-1.57 2.68-3.88 2.68-6.62z"/>
                <path fill="#34A853" d="M9 18c2.43 0 4.47-.8 5.96-2.18l-2.92-2.26c-.8.54-1.83.86-3.04.86-2.34 0-4.32-1.58-5.03-3.71H.96v2.33A9 9 0 0 0 9 18z"/>
                <path fill="#FBBC05" d="M3.97 10.71A5.41 5.41 0 0 1 3.69 9c0-.6.1-1.17.28-1.71V4.96H.96A9 9 0 0 0 0 9c0 1.45.35 2.82.96 4.04l3.01-2.33z"/>
                <path fill="#EA4335" d="M9 3.58c1.32 0 2.51.45 3.44 1.35l2.58-2.59C13.46.89 11.43 0 9 0A9 9 0 0 0 .96 4.96l3.01 2.33C4.68 5.16 6.66 3.58 9 3.58z"/>
              </svg>
              <span id="googleLabel">Continue with Google</span>
            </button>
            <div class="or-row" aria-hidden="true"><span>or with email</span></div>
          </div>
          <div class="field">
            <label for="email">Email</label>
            <input id="email" type="email" autocomplete="username" placeholder="you@company.com" spellcheck="false" autocapitalize="none" />
          </div>
          <div class="field" id="passwordField">
            <label for="password">Password</label>
            <input id="password" type="password" autocomplete="current-password" placeholder="8+ characters" />
          </div>
          <div class="actions">
            <button class="btn" id="primary" type="button">Sign in</button>
            <div class="alt-links">
              <button class="tl" id="toggle" type="button">Create account</button>
              <button class="tl" id="forgotBtn" type="button">Forgot password?</button>
            </div>
          </div>
        </div>
        <div class="msg" id="msg" role="status"></div>
        <div class="done" id="done">
          <div class="done-head"><span class="stamp" aria-hidden="true"><svg viewBox="0 0 14 14" fill="none" stroke="currentColor" stroke-width="1.4"><path d="M2.5 7.4l2.9 2.8 6-6.4"/></svg></span><span class="mono">Session ready</span></div>
          <h2 id="doneTitle">Return to Coppr</h2>
          <p id="doneCopy">Your session is ready. If the desktop app did not open automatically, use the button below.</p>
          <button class="btn" id="openApp" type="button">Open Coppr desktop</button>
        </div>
          </section>
          <div class="tblock">
            <div class="note"><span class="k">Note</span><p class="v" id="sideCopy">Sign in with the account that owns your Coppr Cloud library access and organizations.</p></div>
            <div class="hl"><span class="k">Dwg</span><span class="v">AUTH-01</span></div>
            <div><span class="k">Rev</span><span class="v">A</span></div>
            <div><span class="k">Sheet</span><span class="v">1 / 1</span></div>
          </div>
        </div>
      </figure>
    </div>
  </main>

  <footer class="foot">
    <div class="wrap mono">
      <div class="foot-meta">
        <span>© 2026 Coppr · Agentic EDA</span>
        <a href="https://copprlab.com/privacy/" target="_blank" rel="noopener">Privacy</a>
        <a href="https://copprlab.com/terms/" target="_blank" rel="noopener">Terms</a>
      </div>
      <span id="footHint">Keep the desktop app running</span>
    </div>
  </footer>

  <script>
    /* Enter in the email field moves to the password, or submits when it is filled. */
    (function () {
      var email = document.getElementById("email");
      var password = document.getElementById("password");
      email.addEventListener("keydown", function (e) {
        if (e.key !== "Enter") return;
        e.preventDefault();
        var passwordField = document.getElementById("passwordField");
        if ((passwordField && passwordField.style.display === "none") || password.value) {
          document.getElementById("primary").click();
        } else {
          password.focus();
        }
      });
    })();
  </script>
  <script>
    /* The sign-in script fills #handoffItem only in `copper login` (CLI) mode, and it
       runs before DOMContentLoaded, so use that as the signal to point the footer at
       the terminal instead of the desktop app. */
    document.addEventListener("DOMContentLoaded", function () {
      if (document.getElementById("handoffItem").textContent.trim()) {
        document.getElementById("footHint").textContent = "Keep the terminal open until it confirms";
      }
    });
  </script>

  <script type="module">
    const CONFIG = {
      supabaseUrl: "https://nfyhhinszpieazzmsdqq.supabase.co",
      anonKey: "sb_publishable_sC9KdiNgPvNZHwmOpYu6qQ_zjmHkMNA",
      redirectTo: "copper://auth/callback",
      emailRedirectTo: new URL(window.location.pathname, window.location.origin).toString(),
      passwordResetRedirectTo: "https://copprlab.com/console/reset-password",
    };
    const PKCE_VERIFIER_KEY = "coppr_auth_pkce_verifier";

    const params = new URLSearchParams(location.search);
    let mode = params.get("mode") === "sign_up" ? "sign_up" : "sign_in";
    let pendingHandoffUrl = null;
    /* `copper login` serves this same page from a loopback port and waits for
       the session there. Only honoured on loopback, so a page served anywhere
       else can never be talked into posting a session to a local port. The
       state is the nonce the CLI generated; it rejects any post without it. */
    const cliState = params.get("state");
    const cliMode =
      params.get("cli") === "1" &&
      !!cliState &&
      (location.hostname === "127.0.0.1" || location.hostname === "localhost");

    const title = document.getElementById("title");
    const lead = document.getElementById("lead");
    const eyebrow = document.getElementById("eyebrow");
    const cta = document.getElementById("cta");
    const sideCopy = document.getElementById("sideCopy");
    const oauthBlock = document.getElementById("oauthBlock");
    const googleBtn = document.getElementById("googleBtn");
    const googleLabel = document.getElementById("googleLabel");
    const emailEl = document.getElementById("email");
    const passwordField = document.getElementById("passwordField");
    const passwordEl = document.getElementById("password");
    const primary = document.getElementById("primary");
    const toggle = document.getElementById("toggle");
    const forgotBtn = document.getElementById("forgotBtn");
    const msg = document.getElementById("msg");
    const done = document.getElementById("done");
    const doneCopy = document.getElementById("doneCopy");
    const openApp = document.getElementById("openApp");

    function setBusy(busy) {
      primary.disabled = busy;
      toggle.disabled = busy;
      googleBtn.disabled = busy;
      forgotBtn.disabled = busy;
    }

    function setMode(next) {
      mode = next;
      const signup = mode === "sign_up";
      const forgot = mode === "forgot";
      oauthBlock.style.display = forgot ? "none" : "";
      passwordField.style.display = forgot ? "none" : "";
      forgotBtn.style.display = mode === "sign_in" ? "" : "none";
      googleLabel.textContent = signup ? "Sign up with Google" : "Continue with Google";
      title.innerHTML = forgot
        ? "Reset <em>password.</em>"
        : signup
          ? "Create <em>account.</em>"
          : "Sign <em>in.</em>";
      lead.textContent = forgot
        ? "Enter your email and we will send a link to choose a new password."
        : signup
          ? "A personal organization and $2 starter credit are provisioned automatically."
          : cliMode
            ? "Continue here to sign the Coppr CLI in to Coppr Cloud."
            : "Continue here, then return to the Coppr desktop app.";
      eyebrow.textContent = forgot ? "Password" : signup ? "New account" : "Account";
      cta.textContent = signup
        ? "Join Coppr Cloud."
        : "Your next board starts with a sentence.";
      sideCopy.textContent = forgot
        ? "Open the reset link in your browser, choose a new password, then sign in here."
        : signup
          ? cliMode
            ? "Sign up with Google for instant CLI login, or confirm your email and run copper login again."
            : "Sign up with Google for instant access, or confirm your email to return to the desktop app."
          : "Sign in with the account that owns your Coppr Cloud library access and organizations.";
      primary.textContent = forgot ? "Send reset link" : signup ? "Create account" : "Sign in";
      toggle.textContent = forgot ? "Back to sign in" : signup ? "Have an account? Sign in" : "Create account";
      passwordEl.autocomplete = signup ? "new-password" : "current-password";
      document.title = (forgot ? "Reset password" : signup ? "Create account" : "Sign in") + " — Coppr";
    }

    function setMessage(text, kind) {
      msg.textContent = text || "";
      msg.className = "msg" + (kind ? " " + kind : "");
    }

    function buildHandoffUrl(session) {
      // Query params, not hash: Windows protocol handlers commonly drop fragments.
      const query = new URLSearchParams({
        access_token: session.access_token,
        refresh_token: session.refresh_token,
        expires_in: String(session.expires_in ?? 3600),
        token_type: session.token_type ?? "bearer",
        type: "desktop",
      });
      return CONFIG.redirectTo + "?" + query.toString();
    }

    async function handoffToCli(session) {
      setMessage("Handing the session to your terminal…");
      const res = await fetch("/callback", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({
          state: cliState,
          access_token: session.access_token,
          refresh_token: session.refresh_token,
          expires_in: session.expires_in ?? 3600,
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        throw new Error(data.error || "The terminal did not accept the session (" + res.status + "). Run copper login again.");
      }
      document.getElementById("doneTitle").textContent = "Return to your terminal";
      doneCopy.textContent = "The Coppr CLI is signed in" + (data.email ? " as " + data.email : "") + ". You can close this tab.";
      openApp.style.display = "none";
      done.classList.add("visible");
      setMessage("Signed in.", "ok");
    }

    function handoffToDesktop(session, copy) {
      if (cliMode) return handoffToCli(session);
      pendingHandoffUrl = buildHandoffUrl(session);
      doneCopy.textContent = copy ||
        "Your session is ready. If Coppr did not open automatically, press the button below while the desktop app is running.";
      done.classList.add("visible");
      setMessage("Session ready.", "ok");
      // Attempt deep-link handoff. Windows may prompt on first use.
      window.location.href = pendingHandoffUrl;
    }

    async function authRequest(path, body, redirectTo) {
      const url = new URL(CONFIG.supabaseUrl + "/auth/v1/" + path);
      if (redirectTo) {
        url.searchParams.set("redirect_to", redirectTo);
      } else if (path === "signup") {
        url.searchParams.set("redirect_to", CONFIG.emailRedirectTo);
      }
      const res = await fetch(url.toString(), {
        method: "POST",
        headers: {
          "content-type": "application/json",
          apikey: CONFIG.anonKey,
          authorization: "Bearer " + CONFIG.anonKey,
        },
        body: JSON.stringify(body),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        throw new Error(data.error_description || data.msg || data.error || ("Auth failed (" + res.status + ")"));
      }
      return data;
    }

    function base64UrlEncode(bytes) {
      let binary = "";
      for (let i = 0; i < bytes.length; i++) binary += String.fromCharCode(bytes[i]);
      return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/g, "");
    }

    async function startGoogleOAuth() {
      setBusy(true);
      done.classList.remove("visible");
      setMessage("Redirecting to Google…");
      try {
        const returnUrl = cliMode
          ? new URL(location.pathname + "?cli=1&state=" + encodeURIComponent(cliState), location.origin).toString()
          : CONFIG.emailRedirectTo;
        const authUrl = new URL(CONFIG.supabaseUrl + "/auth/v1/authorize");
        authUrl.searchParams.set("provider", "google");
        authUrl.searchParams.set("redirect_to", returnUrl);
        if (window.crypto && window.crypto.subtle && window.crypto.getRandomValues) {
          const bytes = new Uint8Array(32);
          window.crypto.getRandomValues(bytes);
          const verifier = base64UrlEncode(bytes);
          const digest = await window.crypto.subtle.digest("SHA-256", new TextEncoder().encode(verifier));
          const challenge = base64UrlEncode(new Uint8Array(digest));
          sessionStorage.setItem(PKCE_VERIFIER_KEY, verifier);
          authUrl.searchParams.set("code_challenge", challenge);
          authUrl.searchParams.set("code_challenge_method", "s256");
        }
        window.location.href = authUrl.toString();
      } catch (err) {
        setMessage(err instanceof Error ? err.message : String(err), "error");
        setBusy(false);
      }
    }

    async function submit() {
      const email = emailEl.value.trim();
      if (mode === "forgot") {
        if (!email) {
          setMessage("Enter your email address.", "error");
          return;
        }
        setBusy(true);
        done.classList.remove("visible");
        setMessage("Sending reset link…");
        try {
          await authRequest("recover", { email }, CONFIG.passwordResetRedirectTo);
          setMessage("If an account exists for " + email + ", a password reset link is on its way.", "ok");
          setMode("sign_in");
        } catch (err) {
          setMessage(err instanceof Error ? err.message : String(err), "error");
        } finally {
          setBusy(false);
        }
        return;
      }
      const password = passwordEl.value;
      if (!email || password.length < 8) {
        setMessage("Enter an email and a password with at least 8 characters.", "error");
        return;
      }
      setBusy(true);
      done.classList.remove("visible");
      setMessage(mode === "sign_up" ? "Creating account…" : "Signing in…");
      try {
        const data = mode === "sign_up"
          ? await authRequest("signup", {
              email,
              password,
              data: {},
              gotrue_meta_security: {},
            })
          : await authRequest("token?grant_type=password", { email, password });

        const session = data.access_token ? data : data.session;
        if (session?.access_token && session?.refresh_token) {
          await handoffToDesktop(session);
          return;
        }
        if (mode === "sign_up") {
          setMessage(
            cliMode
              ? "Check your email and confirm the address, then run copper login again."
              : "Check your email and confirm the address. The confirmation link will return you here, then open Coppr.",
            "ok",
          );
          setMode("sign_in");
        } else {
          throw new Error("No session returned. Confirm your email, then try again.");
        }
      } catch (err) {
        setMessage(err instanceof Error ? err.message : String(err), "error");
      } finally {
        setBusy(false);
      }
    }

    function cleanUrlParams(keysToRemove) {
      const next = new URLSearchParams(location.search);
      for (const k of keysToRemove) next.delete(k);
      const qs = next.toString();
      history.replaceState({}, "", location.pathname + (qs ? "?" + qs : ""));
    }

    /** OAuth PKCE returns (?code=...) and email confirmation returns (#access_token=...) land here. */
    async function consumeAuthReturn() {
      const search = new URLSearchParams(location.search);
      const hash = new URLSearchParams(location.hash.replace(/^#/, ""));
      const errorDescription =
        search.get("error_description") ||
        hash.get("error_description") ||
        search.get("error") ||
        hash.get("error");
      if (errorDescription) {
        setMessage(decodeURIComponent(errorDescription.replace(/\+/g, " ")), "error");
        cleanUrlParams(["error", "error_code", "error_description", "code"]);
        return true;
      }

      const code = search.get("code");
      if (code) {
        const verifier = sessionStorage.getItem(PKCE_VERIFIER_KEY);
        sessionStorage.removeItem(PKCE_VERIFIER_KEY);
        cleanUrlParams(["code"]);
        if (!verifier) {
          setMessage("Google sign-in expired or opened in a different tab. Please try again.", "error");
          return true;
        }
        setBusy(true);
        setMessage("Completing Google sign-in…");
        try {
          const data = await authRequest("token?grant_type=pkce", {
            auth_code: code,
            code_verifier: verifier,
          });
          const session = data.access_token ? data : data.session;
          if (!session?.access_token || !session?.refresh_token) {
            throw new Error("Google sign-in did not return a session. Please try again.");
          }
          await handoffToDesktop(
            session,
            cliMode ? undefined : "Signed in with Google. Returning you to the Coppr desktop app.",
          );
        } catch (err) {
          setMessage(err instanceof Error ? err.message : String(err), "error");
        } finally {
          setBusy(false);
        }
        return true;
      }

      const accessToken = hash.get("access_token");
      const refreshToken = hash.get("refresh_token");
      if (!accessToken || !refreshToken) return false;
      cleanUrlParams([]);
      try {
        await handoffToDesktop(
          {
            access_token: accessToken,
            refresh_token: refreshToken,
            expires_in: Number(hash.get("expires_in") || 3600),
            token_type: hash.get("token_type") || "bearer",
          },
          cliMode ? undefined : "Signed in. Returning you to the Coppr desktop app.",
        );
      } catch (err) {
        setMessage(err instanceof Error ? err.message : String(err), "error");
      }
      return true;
    }

    setMode(mode);
    if (cliMode) {
      document.getElementById("handoffItem").textContent = "Your terminal receives it on this computer only";
      document.title = "Sign in — Coppr CLI";
    }
    void consumeAuthReturn();

    googleBtn.addEventListener("click", () => void startGoogleOAuth());
    forgotBtn.addEventListener("click", () => {
      setMessage("");
      setMode("forgot");
      emailEl.focus();
    });
    toggle.addEventListener("click", () => {
      setMessage("");
      setMode(mode === "sign_in" ? "sign_up" : "sign_in");
    });
    primary.addEventListener("click", () => void submit());
    openApp.addEventListener("click", () => {
      if (pendingHandoffUrl) window.location.href = pendingHandoffUrl;
    });
    passwordEl.addEventListener("keydown", (e) => {
      if (e.key === "Enter") void submit();
    });
  </script>
</body>
</html>
"""
