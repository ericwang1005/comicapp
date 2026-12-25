// 往下捲超過一個畫面才顯示「回到頂端」
const toTop = document.getElementById('btn-back-to-top');

function updateToTop(){
    toTop.hidden = window.scrollY < window.innerHeight;
}
window.addEventListener('scroll', updateToTop, {passive: true});
updateToTop();

toTop.addEventListener('click', function(){
    window.scrollTo({top: 0});
});

// 搜尋是即時爬蟲，來源網站慢時要等幾秒：送出後鎖住按鈕並顯示進度，避免重複送出
const searchForm = document.forms.search;
const searchButton = searchForm.querySelector('button');

searchForm.addEventListener('submit', function(){
    searchButton.disabled = true;
    searchButton.textContent = '搜尋中…';
});
// 按上一頁回來時，瀏覽器可能還原成送出後的狀態
window.addEventListener('pageshow', function(){
    searchButton.disabled = false;
    searchButton.textContent = '搜尋';
});
