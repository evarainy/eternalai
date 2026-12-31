import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { screen } from '@testing-library/react';

/*
 * 样式表原文；用来核对画板给的尺寸真的写进了 CSS，而不是只写在注释里。`new URL()` 在这一屏里解析出的
 * 是 jsdom 的 URL 实例，`fileURLToPath` 不认，所以先取 `.href` 交给它自己解析。
 * Windows 工作树检出可能带 CRLF，只将 `\r\n` 规范为 `\n` 以按逻辑行匹配源码断言。
 */
export function readSource(relativePath: string): string {
  return readFileSync(
    fileURLToPath(new URL(relativePath, import.meta.url).href),
    'utf-8',
  ).replace(/\r\n/g, '\n');
}

export function shellElement(): HTMLElement {
  const shell = screen.getByTestId('app-main').parentElement;
  if (shell === null) {
    throw new Error('AppShell root element is missing.');
  }
  return shell;
}
