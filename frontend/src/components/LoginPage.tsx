import { ConfigProvider } from "antd";
import { useCallback, useRef, useState } from "react";
import type { AuthConfig } from "../api/auth";
import { PRIVACY_PATH } from "../lib/privacyMail";
import { antdTheme } from "../theme/antd";
import { AuthPanel } from "./AuthForms";
import { FilingFooter } from "./ComplianceNotice";
import { ReportPortal } from "./ReportPortal";
import "../styles/reports.css";

export function LoginPage({ authConfig }: { authConfig?: AuthConfig }) {
  const [portal, setPortal] = useState(false);
  const saveDraftRef = useRef<(() => void) | null>(null);
  const registerDraftSaver = useCallback((saver: (() => void) | null) => {
    saveDraftRef.current = saver;
  }, []);

  const page = (
    <main className="login-page melon-login-page">
      <div className="login-stage">
        <section className="login-visual melon-login-visual" aria-hidden="true">
          <img
            className="login-visual-img"
            src="/assets/brand/melonclaw-login-glass.webp"
            alt=""
          />
        </section>

        <div className={`login-form-pane${portal ? " login-content-scroll" : ""}`}>
          <div className="login-form-body">
            <section
              className={`login-form-card melon-login-form${portal ? " is-portal" : ""}`}
              aria-label={portal ? "意见反馈" : "登录 MelonClaw"}
            >
              {portal ? (
                <ReportPortal onBack={() => setPortal(false)} />
              ) : (
                <>
                  <header className="login-brand-header">
                    <span className="melon-login-logo">
                      <img src="/assets/brand/melonclaw-word-transparent.webp" alt="MelonClaw" />
                    </span>
                    <h1 className="melon-login-heading">开启智能协作</h1>
                  </header>
                  <AuthPanel authConfig={authConfig} onRegisterDraftSaver={registerDraftSaver} />
                </>
              )}
            </section>
          </div>

          <div className="login-footer">
            <div className="login-footer-links">
              <a
                className="login-footer-link"
                href={PRIVACY_PATH}
                onClick={() => saveDraftRef.current?.()}
              >
                隐私说明
              </a>
              {!portal ? (
                <>
                  <span className="login-footer-sep" aria-hidden="true">·</span>
                  <button
                    type="button"
                    className="login-footer-link login-report-entry"
                    onClick={() => setPortal(true)}
                  >
                    意见反馈
                  </button>
                </>
              ) : null}
            </div>
            <FilingFooter />
          </div>
        </div>
      </div>
    </main>
  );

  return <ConfigProvider theme={antdTheme}>{page}</ConfigProvider>;
}
