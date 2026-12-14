const $ = s => document.querySelector(s);
const drop = $('#drop'), pick = $('#pick');
if (drop) {
  pick.onchange = () => drop.submit();
  drop.ondragover = e => { e.preventDefault(); drop.classList.add('over'); };
  drop.ondragleave = () => drop.classList.remove('over');
  drop.ondrop = e => { e.preventDefault(); pick.files = e.dataTransfer.files; drop.submit(); };
}
document.addEventListener('click', e => {
  const t = e.target;
  if (t.dataset.share) {
    $('#share form').action = t.dataset.share;
    $('#sname').textContent = t.dataset.name;
    $('#share').showModal();
  }
  if ('close' in t.dataset) t.closest('dialog').close();
  if ('copy' in t.dataset) {
    $('#link').select();
    navigator.clipboard ? navigator.clipboard.writeText($('#link').value) : document.execCommand('copy');
    t.textContent = 'Copied';
  }
});
document.addEventListener('submit', e => {
  if (e.target.dataset.confirm && !confirm(e.target.dataset.confirm)) e.preventDefault();
});
