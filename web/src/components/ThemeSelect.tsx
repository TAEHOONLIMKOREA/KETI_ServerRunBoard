import { THEME_OPTIONS, useThemePref } from "../prefs";

/** 내 정보의 테마. 서버가 아니라 이 브라우저의 localStorage 에 두므로 다른 사람·다른 브라우저에는 적용되지 않는다. */
export function ThemeSelect() {
  const [pref, setPref] = useThemePref();
  return (
    <div className="form">
      <div className="form-title">테마</div>
      <div className="seg theme-seg" role="group" aria-label="테마">
        {THEME_OPTIONS.map((o) => (
          <button key={o.key} type="button" aria-pressed={o.key === pref} onClick={() => setPref(o.key)}>
            {o.label}
          </button>
        ))}
      </div>
    </div>
  );
}
