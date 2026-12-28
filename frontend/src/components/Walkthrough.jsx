import React, { useCallback, useEffect, useState } from 'react';

// 内嵌走查引导（用户面）：5 分钟依次走完五步，逐步提示、可跳过、可重开。
// 每一步都切到对应页签，引导卡悬浮在右下角，不遮挡主操作区；
// 跳过或完成后写入 localStorage，不再自动弹出，顶部「5分钟走查」可随时重开。
export const WALKTHROUGH_STORAGE_KEY = 'ontology-os.walkthrough.v1';

export const WALKTHROUGH_STEPS = [
  {
    id: 'workbench',
    tab: 'work',
    title: '工作台处置',
    body: '延期采购订单按风险分排队，规则自动标记须升级与缺料风险。点选一张订单，右侧看风险分拆解与齐套率，再执行处置。',
    tryIt: '试一试：点「催交」；或把改期改成 +10 天，看规则如何拒绝并说明原因。',
  },
  {
    id: 'objects',
    tab: 'objects',
    title: '对象浏览器',
    body: '按对象类型浏览全部对象，可按编号、名称或任意字段搜索。详情里有派生指标和关联对象，点击即可沿链接跳转。',
    tryIt: '试一试：搜一个订单号打开详情，点一个关联对象，再用「返回上一个」退回来。',
  },
  {
    id: 'cargo',
    tab: 'cargo',
    title: '货在哪',
    body: '按箱单号查一票货的当前位置与状态，待决策队列会把需要拍板的货物顶到前面，每票货都有全生命周期时间线。',
    tryIt: '试一试：输入箱单号 BL-2026-001 查询，或点「全部货物」逐票点开看时间线。',
  },
  {
    id: 'ask',
    tab: 'ask',
    title: '问数',
    body: '用一句话问数，系统按本体对象与字段解析计数、求和、平均和分组，回答带口径与出处对象；听不懂会明说，不编数。',
    tryIt: '试一试：点示例「延期采购订单有多少？」，再核对答案下方的口径与出处。',
  },
  {
    id: 'audit',
    tab: 'audit',
    title: '审计日志',
    body: '一切状态变更都经动作引擎并写审计，被规则拒绝的动作也留痕。可按动作与结果筛选，并按当前筛选导出 CSV。',
    tryIt: '试一试：按结果筛「被拒绝 rejected」，找到刚才改期被拒的那条记录。',
  },
];

function readSaved() {
  try {
    return JSON.parse(window.localStorage.getItem(WALKTHROUGH_STORAGE_KEY));
  } catch {
    return null;
  }
}

function save(status, step) {
  try {
    window.localStorage.setItem(
      WALKTHROUGH_STORAGE_KEY, JSON.stringify({ status, step }));
  } catch {
    // 隐私模式等场景下 localStorage 不可用：走查照常可用，只是不记忆。
  }
}

// openSignal 递增时（顶部按钮）从第一步重开；首次访问（无记录）自动打开。
export default function Walkthrough({ onGo, openSignal }) {
  const [open, setOpen] = useState(false);
  const [stepIndex, setStepIndex] = useState(0);

  const goToStep = useCallback((index) => {
    const next = Math.min(Math.max(index, 0), WALKTHROUGH_STEPS.length - 1);
    setStepIndex(next);
    onGo(WALKTHROUGH_STEPS[next].tab);
  }, [onGo]);

  const start = useCallback(() => {
    setOpen(true);
    goToStep(0);
  }, [goToStep]);

  // 首次访问自动打开；已跳过/已完成的不再打扰。
  useEffect(() => {
    if (!readSaved()) start();
    // 只在挂载时判断一次，start 变化不重跑。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // 顶部「5分钟走查」重开（openSignal 从 0 递增）。
  useEffect(() => {
    if (openSignal > 0) start();
  }, [openSignal, start]);

  const close = useCallback((status) => {
    save(status, stepIndex);
    setOpen(false);
  }, [stepIndex]);

  useEffect(() => {
    if (!open) return undefined;
    const onKey = (e) => { if (e.key === 'Escape') close('skipped'); };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [open, close]);

  if (!open) return null;

  const step = WALKTHROUGH_STEPS[stepIndex];
  const isLast = stepIndex === WALKTHROUGH_STEPS.length - 1;

  return (
    <section className="walkthrough" role="dialog" aria-label="5分钟走查引导">
      <div className="walkthrough-head">
        <strong>5分钟走查</strong>
        <span className="hint">
          第 {stepIndex + 1} / {WALKTHROUGH_STEPS.length} 步
        </span>
        <button className="icon-btn" aria-label="跳过走查"
          onClick={() => close('skipped')}>✕</button>
      </div>
      <div className="walkthrough-progress" aria-hidden="true">
        {WALKTHROUGH_STEPS.map((s, i) => (
          <button key={s.id} tabIndex={-1}
            className={`walkthrough-dot${i === stepIndex ? ' active' : ''}`}
            title={s.title} onClick={() => goToStep(i)} />
        ))}
      </div>
      <h3>{step.title}</h3>
      <p>{step.body}</p>
      <p className="walkthrough-try">{step.tryIt}</p>
      <div className="btn-row walkthrough-actions">
        <button className="btn small" disabled={stepIndex === 0}
          onClick={() => goToStep(stepIndex - 1)}>上一步</button>
        {isLast ? (
          <button className="btn small primary"
            onClick={() => close('done')}>完成走查</button>
        ) : (
          <button className="btn small primary"
            onClick={() => goToStep(stepIndex + 1)}>下一步</button>
        )}
        <button className="btn small ghost"
          onClick={() => close('skipped')}>跳过走查</button>
      </div>
      <p className="hint">跳过后不再自动弹出，顶部「5分钟走查」随时可重开。</p>
    </section>
  );
}
