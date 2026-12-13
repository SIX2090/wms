// 光能觉醒 · 登录与提交不依赖媒体加载。
(() => {
    'use strict';
    const desktop = matchMedia('(min-width: 768px)');
    const reduced = matchMedia('(prefers-reduced-motion: reduce)');
    const byId = id => document.getElementById('light-' + id);
    const intro = byId('intro');
    const idle = byId('idle');
    const sound = byId('sound');
    const volume = byId('volume');
    const form = document.getElementById('loginForm');
    const fields = form.elements;
    let playing = false;
    let timer;
    let generation = 0;

    function read(key) {
        try { return localStorage.getItem('wms.light.' + key); }
        catch { return null; }
    }
    function save(key, value) {
        try { localStorage.setItem('wms.light.' + key, value); }
        catch { /* 隐私模式仍可操作当前页面。 */ }
    }
    volume.value = read('volume') ?? volume.value;
    intro.volume = volume.valueAsNumber / 100;
    let mutedPreference = read('mute') === '1' || !intro.volume;
    intro.muted = mutedPreference;
    function paintSound() {
        const label = intro.muted ? '开启声音' : '静音';
        sound.title = label;
        sound.setAttribute('aria-label', label);
        sound.firstElementChild.className = intro.muted ? 'bi bi-volume-mute' : 'bi bi-volume-up';
    }
    function adjustSound(muted) {
        if (!muted && !volume.valueAsNumber) volume.value = 60;
        intro.volume = volume.valueAsNumber / 100;
        mutedPreference = muted;
        intro.muted = muted;
        save('mute', muted ? '1' : '0');
        save('volume', volume.value);
        paintSound();
    }
    sound.onclick = () => adjustSound(!intro.muted);
    volume.oninput = () => adjustSound(!volume.valueAsNumber);
    paintSound();

    function background() {
        if (playing || !desktop.matches || reduced.matches || document.hidden) {
            idle.pause();
            return;
        }
        if (!idle.src) idle.src = idle.dataset.src;
        idle.play().catch(() => { /* 静态仓库背景始终可见。 */ });
    }
    function finish() {
        if (!playing) return;
        playing = false;
        generation++;
        clearTimeout(timer);
        document.body.classList.remove('light-playing');
        intro.pause();
        background();
        if (!document.hidden && desktop.matches) {
            const target = fields.username.value ? fields.password : fields.username;
            target.focus({preventScroll: true});
        }
    }
    function play() {
        if (document.hidden) return;
        const current = ++generation;
        // 覆盖无法开始、缓冲卡死和丢失 ended 事件三种情况。
        timer = setTimeout(finish, 9500);
        intro.play().catch(error => {
            if (current !== generation) return;
            if (error.name !== 'NotAllowedError' || intro.muted) return finish();
            // 浏览器限制有声自动播放，只临时静音，不覆盖个人设置。
            intro.muted = true;
            paintSound();
            intro.play().catch(() => { if (current === generation) finish(); });
        });
    }
    function start() {
        if (playing || !desktop.matches || document.hidden) return;
        showPassword(false);
        if (!intro.src || intro.error) intro.src = intro.dataset.src;
        intro.classList.remove('show-title');
        intro.currentTime = 0;
        intro.muted = mutedPreference;
        paintSound();
        playing = true;
        idle.pause();
        document.body.classList.add('light-playing');
        play();
    }
    // 片尾含旧字标，在粒子汇聚前按媒体时间切到新标题，保留原声和跳过时机。
    intro.ontimeupdate = () => intro.classList.toggle('show-title', intro.currentTime >= 2.6);
    intro.onended = intro.onerror = finish;
    byId('skip').onclick = finish;
    byId('replay').onclick = start;
    const full = byId('full');
    full.hidden = !document.fullscreenEnabled;
    full.onclick = async () => {
        try {
            if (document.fullscreenElement) await document.exitFullscreen();
            else await document.documentElement.requestFullscreen();
        } catch { full.hidden = true; }
    };
    document.addEventListener('fullscreenchange', () => {
        full.title = document.fullscreenElement ? '退出全屏' : '全屏';
        full.setAttribute('aria-label', full.title);
        full.firstElementChild.className = document.fullscreenElement ? 'bi bi-fullscreen-exit' : 'bi bi-fullscreen';
    });
    document.addEventListener('keydown', event => {
        if (!playing) return;
        if (event.key === 'Escape' || event.key === 'Tab' || form.contains(event.target) ||
            (event.key.length === 1 && event.key !== ' ' && !event.ctrlKey && !event.altKey)) finish();
    });
    form.addEventListener('input', finish);
    form.addEventListener('submit', finish);
    document.addEventListener('visibilitychange', () => {
        if (!playing) return background();
        if (!document.hidden) return play();
        generation++;
        clearTimeout(timer);
        intro.pause();
    });
    window.addEventListener('pagehide', () => {
        finish();
        idle.pause();
        showPassword(false);
    });
    window.addEventListener('pageshow', background);
    function layout() {
        byId('eye').hidden = !desktop.matches;
        if (!desktop.matches || reduced.matches) {
            finish();
            showPassword(false);
        }
        background();
    }
    desktop.addEventListener('change', layout);
    reduced.addEventListener('change', layout);
    byId('eye').hidden = !desktop.matches;
    byId('tools').hidden = false;
    const today = new Date().toDateString();
    const feedback = document.querySelector('.alert, #ipWarning:not([hidden]), #lockHint:not([hidden])');
    if (desktop.matches && !reduced.matches && !document.hidden && !feedback &&
        !fields.username.value && !fields.password.value && read('day') !== today) {
        save('day', today);
        start();
    } else {
        background();
    }
})();
