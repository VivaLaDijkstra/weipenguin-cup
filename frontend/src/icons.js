const paths = {
  arrow: 'M4 12h16m-7-7 7 7-7 7',
  close: 'm6 6 12 12M6 18 18 6',
  sun: 'M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.5 1.5m11 11L19 19M5 19l1.5-1.5m11-11L19 5M17 12a5 5 0 1 1-10 0 5 5 0 0 1 10 0Z',
  moon: 'M21 14A9.5 9.5 0 0 1 10 3a9.5 9.5 0 1 0 11 11Z',
  fish: 'M2 12C6 5 13 5 17 10l5-4c-1.5 4-1.5 8 0 12l-5-4c-4 5-11 5-15-2ZM9 7 12 4l3 4m-6 9 3 3 3-4M7.5 11h.1M11 9.5q2 2.5 0 5',
  flag: 'M5 21V4m0 1c5-5 9 4 15-1v10c-6 5-10-4-15 1',
  signup: 'M14 5H5a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-8M8 16l1-4L19 2l3 3-10 10-4 1Z',
  recommend:
    'M15 21v-1.5c0-2.5-2.5-4.5-6.5-4.5S2 17 2 19.5V21m10.5-14a4 4 0 1 1-8 0 4 4 0 1 1 8 0Zm6.5 1v6m-3-3h6',
  vote: 'M5 12H3l-1 4v5h20v-5l-1-4h-2m-13 4h12M6 13V3h12v10m-9-5 2 2 4-4',
  auction: 'm8 5 8 8m-4-11 7 7-4 4-7-7 4-4Zm-1 8-8 8a2 2 0 0 0 3 3l8-8m-1 8h9M7 7l7 7M13 1l7 7',
  schedule:
    'M5 5h14a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2ZM3 10h18M8 3v4m8-4v4m-8 7h1m3 0h1m3 0h1m-9 3h1m3 0h1',
  playoff: 'M3 3h4v4H3zM3 17h4v4H3zM7 5h5v14H7m5-7h5m0-2h4v4h-4z',
  done: 'M6 3h12v5c0 10-12 10-12 0V3Zm0 2H2c0 5 2 7 6 7m10-7h4c0 5-2 7-6 7m-4 3v4m-5 2h10l-1-2H8Z',
  check: 'm4 12 5 5L20 6',
  undo: 'm10 5-6 6 6 6M4 11h11c4 0 6 3 6 8',
  copy: 'M8 8h13v13H8zM4 16H3V3h13v1',
};

export function icon(name) {
  return `<svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${paths[name]}"/></svg>`;
}

export function decorate(root) {
  root.querySelectorAll('[data-icon]').forEach((node) => (node.outerHTML = icon(node.dataset.icon)));
}

// Only a numeric id selects a drawing. User-supplied names are rendered as text.
export function avatar(id) {
  const styles = [
    [
      '#edd3b7',
      '#d64429',
      '<path d="M5 24Q27 11 53 23l2 8Q25 20 4 32Z" fill="currentColor" stroke="#282621" stroke-width="2"/><path d="m50 23 11-6-3 8 5 3-11 2" fill="currentColor"/>',
    ],
    [
      '#d3dddb',
      '#436366',
      '<path d="M5 26C5 3 49-4 54 26Z" fill="currentColor"/><path d="M3 22h53v7H3z" fill="#71918b" stroke="#242421" stroke-width="2"/><circle cx="31" cy="6" r="5" fill="#fbf2dc"/>',
    ],
    [
      '#ebdfc0',
      '#ce872c',
      '<path d="m12 23-4-16 13 7 9-13 9 13 13-7-5 16Z" fill="#efbd55" stroke="#252421" stroke-width="2"/><circle cx="30" cy="15" r="3" fill="#da552f"/>',
    ],
    [
      '#dad7e7',
      '#736695',
      '<path d="M3 32C3 2 55 2 55 33" fill="none" stroke="#535071" stroke-width="5"/><rect x="0" y="29" width="10" height="17" rx="4" fill="currentColor"/><rect x="49" y="29" width="10" height="17" rx="4" fill="currentColor"/>',
    ],
  ];
  const [bg, color, accessory] = styles[(id - 1) % styles.length];
  return `<svg class="avatar" viewBox="0 0 60 60" aria-hidden="true" style="background:${bg};color:${color}">
    <path fill="#272724" d="M1 66 5 32C7 1 51 1 54 32l5 34"/>
    <path fill="#fff9e9" d="M10 58C0 34 15 19 29 30c16-11 31 5 19 30Z"/>
    <path d="M20 36v3m17-3v3" stroke="#282521" stroke-width="4.5" stroke-linecap="round"/>
    <path d="M22 43q7-7 14 0-7 7-14 0Z" stroke="#282521" stroke-width="1.5" fill="#fab747"/>
    <path d="M5 50q27 11 50 0l3 11H3Z" fill="currentColor"/>${accessory}</svg>`;
}
