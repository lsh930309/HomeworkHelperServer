import React from 'react';
import { createRoot } from 'react-dom/client';
import App from './App';
// 차트 캔버스는 글꼴이 준비된 뒤 그려야 대시보드 글꼴로 표시된다. 실패해도 기본 글꼴로 화면은 연다.
const render = () => createRoot(document.getElementById('root')!).render(<App />);
document.fonts.load('1em ' + getComputedStyle(document.documentElement).fontFamily).then(render, render);
