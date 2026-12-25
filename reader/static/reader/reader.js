(function(){
    const body = document.body;
    const main = document.getElementById('pages');
    const pages = Array.from(main.querySelectorAll('.reader-page'));
    const end = main.querySelector('.reader-end');
    const slides = pages.concat(end);  // 最後一格是「看完了」
    const counter = document.getElementById('page-count');
    const prevButton = document.getElementById('prev-page');
    const nextButton = document.getElementById('next-page');
    const modeButton = document.getElementById('toggle-mode');
    const pageKey = 'reader:page:' + location.pathname;
    const modeKey = 'reader:mode';
    let current = 0;
    let lastY = 0;

    // 無痕模式或關閉網站資料時 localStorage 會丟例外，不能因此讓閱讀器壞掉
    function load(key){
        try{ return localStorage.getItem(key); }catch(e){ return null; }
    }
    function save(key, value){
        try{ localStorage.setItem(key, value); }catch(e){}
    }

    function isScroll(){ return body.dataset.mode === 'scroll'; }
    function showBars(show){ body.classList.toggle('bars-hidden', !show); }

    function setCurrent(index){
        current = index;
        const page = Math.min(index, pages.length - 1);
        counter.textContent = (page + 1) + ' / ' + pages.length;
        prevButton.disabled = index === 0;
        nextButton.disabled = index === slides.length - 1;
        save(pageKey, page);
    }

    function goTo(index){
        index = Math.max(0, Math.min(index, slides.length - 1));
        if(isScroll()){
            window.scrollTo(0, index === 0 ? 0 : slides[index].offsetTop);
            lastY = window.scrollY;
        }else{
            slides.forEach(function(slide, i){ slide.hidden = i !== index; });
            // 先載入下一頁，翻過去時不用等
            const next = pages[index + 1];
            if(next){ new Image().src = next.querySelector('img').src; }
        }
        setCurrent(index);
    }

    // 翻頁時收起工具列，才不會蓋住圖片；翻到「看完了」時再出現
    function turnPage(step){
        goTo(current + step);
        if(!isScroll()){ showBars(current === slides.length - 1); }
    }

    function setMode(mode){
        const index = current;
        body.dataset.mode = mode;
        modeButton.textContent = mode === 'scroll' ? '改成翻頁' : '改成捲動';
        if(mode === 'scroll'){ slides.forEach(function(slide){ slide.hidden = false; }); }
        goTo(index);
    }

    // 目前頁＝蓋住畫面頂端下方 120px 那條線的頁
    function pageAtTop(){
        const line = window.scrollY + 120;
        let index = 0;
        slides.forEach(function(slide, i){ if(slide.offsetTop <= line){ index = i; } });
        return index;
    }

    window.addEventListener('scroll', function(){
        if(!isScroll()){ return; }
        const y = window.scrollY;
        if(Math.abs(y - lastY) > 5){
            showBars(y < lastY || y <= 0);  // 往下收起，往上出現
            lastY = y;
        }
        const index = pageAtTop();
        if(index !== current){ setCurrent(index); }
    }, {passive: true});

    // 改變視窗大小或手機轉向後，停在同一頁
    let width = window.innerWidth;
    window.addEventListener('resize', function(){
        if(window.innerWidth !== width){
            width = window.innerWidth;
            goTo(current);
        }
    });

    main.addEventListener('click', function(event){
        if(event.target.closest('a, button')){ return; }
        const x = event.clientX / window.innerWidth;
        if(!isScroll() && x > 2 / 3){ turnPage(1); }
        else if(!isScroll() && x < 1 / 3){ turnPage(-1); }
        else{ showBars(body.classList.contains('bars-hidden')); }
    });

    document.addEventListener('keydown', function(event){
        if(event.altKey || event.ctrlKey || event.metaKey || event.shiftKey){ return; }
        if(event.key === 'ArrowRight'){ turnPage(1); }
        if(event.key === 'ArrowLeft'){ turnPage(-1); }
    });

    prevButton.addEventListener('click', function(){ goTo(current - 1); });
    nextButton.addEventListener('click', function(){ goTo(current + 1); });
    modeButton.addEventListener('click', function(){
        const mode = isScroll() ? 'page' : 'scroll';
        setMode(mode);
        save(modeKey, mode);
    });

    // 由我們還原位置，不讓瀏覽器自己捲
    history.scrollRestoration = 'manual';
    const savedPage = parseInt(load(pageKey), 10);
    current = savedPage > 0 && savedPage < pages.length ? savedPage : 0;
    setMode(load(modeKey) === 'page' ? 'page' : 'scroll');
})();
