// Update header clock
function updateClock() {
    const now = new Date();
    document.getElementById('clock').textContent = now.toLocaleString();
}
setInterval(updateClock, 1000);
updateClock();

// Stream handling
const streamImg = document.getElementById('liveStream');
const offlineMsg = document.getElementById('offlineMsg');

function handleStreamError() {
    streamImg.style.display = 'none';
    offlineMsg.style.display = 'block';
}

function handleStreamLoad() {
    streamImg.style.display = 'block';
    offlineMsg.style.display = 'none';
}

function reloadStream() {
    const baseUrl = streamImg.getAttribute('data-feed-url');
    streamImg.src = baseUrl + "?t=" + new Date().getTime();
}

function toggleFullscreen() {
    const container = document.getElementById('streamContainer');
    if (!document.fullscreenElement) {
        container.requestFullscreen().catch(() => {});
    } else {
        document.exitFullscreen();
    }
}

// Filter recordings list
function filterVideos() {
    const query = document.getElementById('searchInput').value.toLowerCase();
    const items = document.querySelectorAll('.recording-item');
    items.forEach(item => {
        const name = item.getAttribute('data-name').toLowerCase();
        item.style.display = name.includes(query) ? 'flex' : 'none';
    });
}

// Video player modal
const modal = document.getElementById('videoModal');
const player = document.getElementById('modalPlayer');
const modalTitle = document.getElementById('modalTitle');

function openModalFromBtn(button) {
    const videoUrl = button.getAttribute('data-url');
    const title = button.getAttribute('data-title');
    openModal(videoUrl, title);
}

function openModal(videoUrl, title) {
    modalTitle.textContent = title;
    player.src = videoUrl;
    modal.classList.add('active');
}

function closeModal() {
    modal.classList.remove('active');
    player.pause();
    player.src = "";
}

function closeModalOnBackdrop(event) {
    if (event.target === modal) {
        closeModal();
    }
}