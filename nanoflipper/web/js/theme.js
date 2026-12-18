// Applied before the first paint (classic script in <head>), so the page does not flash in the other theme.
(function () {
  try {
    var theme = localStorage.getItem('nanoflipper.theme');
    if (theme === 'dark' || theme === 'light') document.documentElement.setAttribute('data-theme', theme);
  } catch (e) { /* private browsing: the system theme stays */ }
})();
