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

// 收藏與進度：在原頁送出，不重新載入。伺服器成功回 204，要先確認回 409（內容是目前進度）；
// 其他情況（登入過期、資料有誤、連線失敗）改用一般表單送出，由瀏覽器顯示原因
async function sendForm(form, confirmed){
    const body = new FormData(form);
    if (confirmed) body.set('confirm', '1');
    let resp;
    try {
        resp = await fetch(form.action, {method: 'POST', body, headers: {'X-Requested-With': 'fetch'}});
    } catch (e) {
        form.submit();
        return false;
    }
    if (resp.status === 204) return true;
    if (resp.status === 409 && !confirmed){
        const progress = await resp.text();
        return confirm(`取消收藏會一併刪除進度「${progress}」，確定嗎？`) && sendForm(form, true);
    }
    form.submit();
    return false;
}

document.addEventListener('submit', async function(event){
    const form = event.target;
    if (!form.matches('.favorite-form, .progress-form')) return;
    event.preventDefault();
    // 不用 disabled 擋重複送出：按鈕一停用，鍵盤焦點就會跑掉
    if (form.dataset.sending) return;
    form.dataset.sending = '1';
    const status = form.querySelector('.progress-status');
    if (status) status.textContent = '';
    const sent = status && form.elements.progress.value;
    const done = await sendForm(form);
    delete form.dataset.sending;
    if (!done) return;
    if (status){
        // 儲存途中又改了字，就不能說已儲存
        status.textContent = form.elements.progress.value === sent ? '已儲存' : '內容有變更，請再按一次儲存';
    } else if ('reload' in form.dataset){
        location.reload();
    } else {
        const removed = form.elements.op.value === 'remove';
        form.elements.op.value = removed ? 'add' : 'remove';
        form.querySelector('.favorite-label').textContent = removed ? '加入收藏' : '取消收藏';
    }
});

// 點開有更新的收藏後，伺服器會取消標示；在新分頁開啟或按上一頁回來時，這一頁也要一致
function clearNewMark(event){
    const link = event.target.closest('.comic-link');
    if (!link || event.button > 1) return;  // 右鍵只是打開選單
    const mark = link.parentElement.querySelector('.comic-new');
    if (mark) mark.remove();
}
document.addEventListener('click', clearNewMark);
document.addEventListener('auxclick', clearNewMark);
