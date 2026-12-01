'use strict';
const $ = selector => document.querySelector(selector);
const form = $('#filters');
const dialog = $('#detail-dialog');
const exportButton = $('#export');
const exportActions = $('#export-actions');
const HTTP_NOT_FOUND = 404;
const MESSAGE_TYPES = {user: 'userMessage', agent: 'agentMessage'};
const PROCESS_PHASES = new Set(['commentary', 'analysis']);
const TEXT_PART_TYPES = new Set(['text', 'input_text', 'output_text', 'Text']);
const IMAGE_PART_TYPES = new Set(['image', 'localImage', 'local_image', 'input_image', 'output_image', 'image_url']);
const MARKDOWN_IMAGE_START = /^!\[(?:\\.|[^\\\]])*\]\(\s*<?/;
const state = {page: 1, pageSize: 20, query: null, listRequest: 0, detailVersion: 0, detail: null, items: [], cursor: -1, more: false, detailBusy: false, detailRequest: null, exporting: false, exportResult: null, indexWasRunning: false};
const escapeHTML = value => String(value ?? '').replace(/[&<>"']/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch]));
const formatTime = seconds => seconds ? new Date(seconds * 1000).toLocaleString('zh-CN', {year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false}) : '—';
const toolNames = {commandExecution:'命令执行',fileChange:'文件修改',reasoning:'思考记录',webSearch:'网页检索',contextCompaction:'上下文整理',subAgentActivity:'子代理活动',mcpToolCall:'工具调用',dynamicToolCall:'动态工具',imageView:'查看图片',imageGeneration:'生成图片',plan:'执行计划',collabAgentToolCall:'协作调用'};

async function requestJSON(path, options) {
  const response = await fetch(path, options);
  const result = await response.json();
  if (!response.ok) {
    const error=new Error(result.error || '请求失败');
    error.status=response.status;
    throw error;
  }
  return result;
}
function api(path, params={}) {
  return requestJSON(path + '?' + new URLSearchParams(params));
}
function post(path, payload) {
  return requestJSON(path, {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(payload)
  });
}
function notify(message) { $('#toast').textContent=message; $('#toast').hidden=false; clearTimeout(notify.timer); notify.timer=setTimeout(()=>$('#toast').hidden=true,3000); }
const literalPattern = text => text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
function highlight(text, query) {
  if (!query) return escapeHTML(text);
  const expression = new RegExp(literalPattern(query), 'gi');
  let cursor=0, html='';
  for (const match of String(text).matchAll(expression)) { html+=escapeHTML(text.slice(cursor,match.index))+'<mark>'+escapeHTML(match[0])+'</mark>'; cursor=match.index+match[0].length; }
  return html+escapeHTML(String(text).slice(cursor));
}
function imagesOf(item) {
  return (item.images || []).filter(image => typeof image?.url === 'string' && image.url.startsWith('/api/image?'));
}
function imagePreview(image) {
  const alt = escapeHTML(image.alt || '会话图片');
  return `<span class="record-image"><button type="button" class="record-image-button" aria-label="放大查看：${alt}" aria-haspopup="dialog"><img src="${escapeHTML(image.url)}" alt="${alt}" loading="lazy" decoding="async"></button><span class="attachment-note" hidden>图片暂不可用 · ${alt}</span></span>`;
}
function appendImages(node, images, shown=new Set()) {
  for (const image of images) {
    if (shown.has(image.url)) continue;
    node.insertAdjacentHTML('beforeend', imagePreview(image));
    shown.add(image.url);
  }
}
function inlineImagePlacements(text, images) {
  return images.filter(image => image.markup && Number.isInteger(image.start_utf16) && text.startsWith(image.markup, image.start_utf16))
    .sort((left, right) => right.start_utf16 - left.start_utf16);
}
function fileLink(file) {
  return `<a class="history-file-link" href="#" data-file-key="${escapeHTML(file.key)}" title="${escapeHTML(file.source)}" aria-haspopup="menu">${escapeHTML(file.label)}</a>`;
}
function inline(text, inlineReferences) {
  // Escape all input; never execute HTML from stored conversations.
  const tokens=[];
  const token = html => { tokens.push(html); return '\u0000'+(tokens.length-1)+'\u0000'; };
  let safe=escapeHTML(text).replace(/`([^`]+)`/g,(_,code)=>token('<code>'+code+'</code>'));
  safe = safe.replace(/\u0001\d+\u0001/g, marker => inlineReferences.has(marker) ? token(inlineReferences.get(marker)()) : marker);
  safe=safe.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g,(_,label,url)=>token('<a href="'+url+'" target="_blank" rel="noopener noreferrer">'+label+'</a>'));
  safe=safe.replace(/\*\*([^*]+)\*\*/g,'<strong>$1</strong>').replace(/~~([^~]+)~~/g,'<del>$1</del>');
  return safe.replace(/\u0000(\d+)\u0000/g,(_,index)=>tokens[Number(index)] || '');
}
function markdown(text, images=[], shown=new Set(), files=[]) {
  let source = String(text);
  const inlineReferences = new Map();
  const placements = inlineImagePlacements(source, images).map(image => ({...image, render: () => {
    shown.add(image.url);
    return imagePreview(image);
  }}));
  for (const file of files) {
    if (Number.isInteger(file.start_utf16) && source.startsWith(file.markup, file.start_utf16)) {
      placements.push({...file, render: () => fileLink(file)});
    }
  }
  let next = source.length;
  for (const reference of placements.sort((left, right) => right.start_utf16 - left.start_utf16)) {
    const start = reference.start_utf16;
    const end = start + reference.markup.length;
    if (end > next) continue;
    const marker = `\u0001${inlineReferences.size}\u0001`;
    inlineReferences.set(marker, reference.render);
    source = source.slice(0, start) + marker + source.slice(end);
    next = start;
  }
  const renderInline = line => inline(line, inlineReferences);
  const lines=source.replace(/\r/g,'').split('\n');
  let html='', index=0;
  while(index<lines.length) {
    const line=lines[index];
    const fence=line.match(/^\s*(`{3,}|~{3,})(.*)$/);
    if(fence) {
      const code=[]; index++;
      const closing=new RegExp('^\\s*'+fence[1][0]+'{'+fence[1].length+',}\\s*$');
      while(index<lines.length&&!closing.test(lines[index])) code.push(lines[index++]);
      if(index<lines.length) index++;
      html+='<div class="code-wrap"><span class="code-language">'+escapeHTML(fence[2].trim())+'</span><pre><code>'+escapeHTML(code.join('\n'))+'</code></pre></div>'; continue;
    }
    if(!line.trim()){index++;continue;}
    const heading=line.match(/^(#{1,6})\s+(.+)$/);
    if(heading){const level=Math.min(heading[1].length+1,4);html+='<h'+level+'>'+renderInline(heading[2])+'</h'+level+'>';index++;continue;}
    if(/^\s*[-*_]{3,}\s*$/.test(line)){html+='<hr>';index++;continue;}
    if(line.includes('|')&&index+1<lines.length&&/^\s*\|?\s*:?-{3,}.*\|/.test(lines[index+1])) {
      const cells = row => row.trim().replace(/^\||\|$/g,'').split('|').map(cell=>cell.trim());
      html+='<table><thead><tr>'+cells(line).map(c=>'<th>'+renderInline(c)+'</th>').join('')+'</tr></thead><tbody>';index+=2;
      while(index<lines.length&&lines[index].includes('|')&&lines[index].trim())html+='<tr>'+cells(lines[index++]).map(c=>'<td>'+renderInline(c)+'</td>').join('')+'</tr>';
      html+='</tbody></table>';continue;
    }
    const list=line.match(/^\s*([-+*]|\d+[.)])\s+(.+)$/);
    if(list){const tag=/\d/.test(list[1])?'ol':'ul';html+='<'+tag+'>';while(index<lines.length){const item=lines[index].match(/^\s*([-+*]|\d+[.)])\s+(.+)$/);if(!item||(/\d/.test(item[1])?'ol':'ul')!==tag)break;html+='<li>'+renderInline(item[2])+'</li>';index++;}html+='</'+tag+'>';continue;}
    if(/^>\s?/.test(line)){html+='<blockquote>'+renderInline(line.replace(/^>\s?/,''))+'</blockquote>';index++;continue;}
    const paragraph=[line];index++;
    while(index<lines.length&&lines[index].trim()&&!/^\s*(#{1,6}\s|`{3,}|~{3,}|[-+*]\s|\d+[.)]\s|>)/.test(lines[index])) paragraph.push(lines[index++]);
    html+='<p>'+paragraph.map(renderInline).join('<br>')+'</p>';
  }
  return html;
}
function currentParams() { const params=Object.fromEntries(new FormData(form));params.include_agents=form.elements.include_agents.checked?'1':'0';return params; }
function updateStatus(status) {
  const element=$('#index-status');
  const warnings=Array.isArray(status.warnings)?status.warnings.filter(Boolean):[];
  const unavailable=Number(status.unavailable)||0;
  element.classList.toggle('ready',!status.running&&!status.error);
  element.classList.toggle('error',Boolean(status.error));
  element.textContent=status.error || (status.running ? `正在更新内容索引 ${status.indexed} / ${status.total} · 更新期间内容查询可能尚未包含全部记录` : status.last_sync ? '内容索引已就绪 · 自动增量更新 · 内容按连续关键词匹配，日期范围含起止当天' : '正在准备内容索引…');
  if(unavailable&&!warnings.length)warnings.push(`${unavailable} 个会话的正文暂不可用；仍可按标题和项目查找。`);
  const warning=$('#source-warnings');
  warning.hidden=!warnings.length;
  warning.textContent=warnings.join('\n');
  $('#source-path').textContent=status.codex_home;
}
async function search(reset=false) {
  if(reset){state.page=1;state.query=currentParams();}
  const serial=++state.listRequest;
  $('#list-state').hidden=false;$('#list-state').className='state-box';$('#list-state').textContent='正在查询…';$('#results-table').hidden=true;$('#page-buttons').replaceChildren();
  const params={...state.query,page:state.page,page_size:state.pageSize};
  history.replaceState(null,'','?'+new URLSearchParams(params)+location.hash);
  try {
    const data=await api('/api/search',params); if(serial!==state.listRequest)return;
    state.page=data.page;$('#total').textContent=data.total.toLocaleString();updateStatus(data.index);
    $('#result-hint').textContent=(state.query.time_field==='created_at'?'按创建时间倒序':'按最近更新时间倒序')+(state.query.content?' · 内容匹配「'+state.query.content+'」':'');
    $('#results').innerHTML=data.items.map(row=>`<tr><td><button class="title-button" data-thread="${escapeHTML(row.id)}">${highlight(row.title,state.query.title)}</button>${row.snippet?'<div class="snippet">'+highlight(row.snippet,state.query.content)+'</div>':''}</td><td><span class="project-tag">${escapeHTML(row.project_name)}</span><div class="path" title="${escapeHTML(row.project_path)}">${escapeHTML(row.project_path)}</div></td><td class="time"><div title="创建时间">${formatTime(row.created_at)}</div><div class="updated" title="更新时间">${formatTime(row.updated_at)}</div></td><td><span class="status-pill ${row.archived?'archived':''}">${row.archived?'已归档':'未归档'}</span></td><td><button class="arrow" data-thread="${escapeHTML(row.id)}" aria-label="查看会话详情">↗</button></td></tr>`).join('');
    $('#list-state').hidden=data.total>0;$('#list-state').textContent='没有找到匹配的会话。试试减少查询条件，或勾选“包含子代理会话”。';$('#results-table').hidden=data.total===0;
    $('#page-info').textContent=data.total?`第 ${(data.page-1)*data.page_size+1}–${Math.min(data.page*data.page_size,data.total)} 条，共 ${data.total} 条`:'共 0 条';
    const pages=[...new Set([1,data.pages,data.page-1,data.page,data.page+1].filter(n=>n>0&&n<=data.pages))].sort((a,b)=>a-b);
    let pagination=`<button class="page-button" data-page="${data.page-1}" ${data.page===1?'disabled':''} aria-label="上一页">‹</button>`,last=0;
    for(const page of pages){if(last&&page-last>1)pagination+='<span class="page-gap">…</span>';pagination+=`<button class="page-button ${page===data.page?'active':''}" data-page="${page}" ${page===data.page?'aria-current="page"':''}>${page}</button>`;last=page;}
    pagination+=`<button class="page-button" data-page="${data.page+1}" ${data.page===data.pages?'disabled':''} aria-label="下一页">›</button>`;$('#page-buttons').innerHTML=pagination;
  }catch(error){if(serial!==state.listRequest)return;$('#list-state').className='state-box error';$('#list-state').textContent=error.message;$('#total').textContent='—';$('#page-info').textContent='查询失败';}
}
function contentText(content) {
  if(typeof content==='string')return content;
  if(Array.isArray(content))return content.map(contentText).filter(Boolean).join('\n');
  if(content&&typeof content==='object')return content.text || contentText(content.content) || '';
  return '';
}
function textOf(item) { const d=item.data; if(item.item_type==='userMessage')return contentText(d.content);if(item.item_type==='agentMessage')return d.text||contentText(d.content);return ['command','aggregatedOutput','aggregated_output','stdout','stderr','text','summary','content','result','output','arguments','changes'].filter(key=>d[key]).map(key=>typeof d[key]==='string'?d[key]:JSON.stringify(d[key],null,2)).join('\n\n') || JSON.stringify(d,null,2); }
function isProcessItem(item) {
  return item.item_type!==MESSAGE_TYPES.user && (item.item_type!==MESSAGE_TYPES.agent || PROCESS_PHASES.has(item.data.phase || item.data.channel));
}
function attachmentNote(node, text) {
  const note = document.createElement('div');
  note.className = 'attachment-note';
  note.textContent = text;
  node.append(note);
}
function renderItems(items) {
  let previous=state.items.length?state.items[state.items.length-1].turn_id:null;
  const fragment=document.createDocumentFragment();
  for(const item of items) {
    if(previous!==item.turn_id){const divider=document.createElement('div');divider.className='turn-divider';divider.textContent='会话轮次 · '+formatTime(item.created_at_ms/1000);fragment.append(divider);previous=item.turn_id;}
    const text=textOf(item), d=item.data, kind=item.item_type, images=imagesOf(item);
    const node=document.createElement(kind==='userMessage'||kind==='agentMessage'?'article':'details');
    if(kind==='userMessage'||kind==='agentMessage'){
      const user=kind==='userMessage';node.className='message '+(user?'user':'agent');
      const shown = new Set();
      node.innerHTML=`<div class="message-head"><span class="message-author"><span class="avatar">${user?'你':'⌘'}</span>${user?'用户':'Codex'}${!user?'<span class="phase">'+(d.phase==='final'?'最终回复':d.phase==='commentary'?'过程说明':'')+'</span>':''}</span><span>${formatTime(item.created_at_ms/1000)} <button class="copy-button">复制</button></span></div><div class="prose">${markdown(text, images, shown, item.files)}</div>`;
      node.querySelector('.copy-button').addEventListener('click',()=>navigator.clipboard.writeText(text).then(()=>notify('已复制')).catch(()=>notify('复制失败，请手动选择文本')));
      appendImages(node.querySelector('.prose'), images, shown);
      if (item.images_missing) attachmentNote(node, `有 ${item.images_missing} 张图片暂不可用，可在原始数据中查看引用。`);
      if (Array.isArray(d.content) && d.content.some(part => part?.type && !TEXT_PART_TYPES.has(part.type) && !IMAGE_PART_TYPES.has(part.type))) {
        attachmentNote(node, '此消息含其他非文本内容，可在原始数据中查看引用。');
      }
    }else{
      node.className='tool';const command=Array.isArray(d.command)?d.command.join(' '):d.command;const summary=command||d.tool||d.name||'';
      node.innerHTML='<summary>'+escapeHTML(toolNames[kind]||kind)+(summary?' · '+escapeHTML(String(summary).slice(0,140)):'')+'</summary><div class="tool-body"></div>';
      // Defer large output DOM allocation until the tool record is expanded.
      node.addEventListener('toggle', () => {
        if (!node.open || node.dataset.rendered) return;
        const body = node.querySelector('.tool-body');
        const pre = document.createElement('pre');
        pre.className = 'tool-output';
        pre.textContent = text;
        body.append(pre);
        appendImages(body, images);
        if (item.images_missing) attachmentNote(body, `有 ${item.images_missing} 张图片暂不可用，可在原始数据中查看引用。`);
        node.dataset.rendered = '1';
      });
    }
    node.classList.toggle('process',isProcessItem(item));
    const raw=document.createElement('details');raw.className='raw-json';raw.innerHTML='<summary>原始数据</summary>';raw.addEventListener('toggle',()=>{if(raw.open&&!raw.dataset.rendered){const pre=document.createElement('pre');pre.textContent=JSON.stringify(d,null,2);raw.append(pre);raw.dataset.rendered='1';}});
    (node.querySelector('.tool-body')||node).append(raw);fragment.append(node);
  }
  $('#messages').append(fragment);state.items.push(...items);
}
const messages = $('#messages');
const recordContextMenu = $('#record-context-menu');
const enlargeImage = $('#enlarge-image');
const fileMenuButtons = [...recordContextMenu.querySelectorAll('[data-file-action]')];
const fileActionStatus = $('#file-action-status');
const imageViewer = $('#image-viewer');
const imageStage = $('#image-viewer-stage');
const imagePicture = $('#image-viewer-picture');
const imageStatus = $('#image-viewer-status');
const imageZoom = $('#image-zoom');
const FIT_IMAGE = 'fit';
const MENU_INSET = 8;
const MENU_KEYS = {contextMenu: 'ContextMenu', f10: 'F10', escape: 'Escape', tab: 'Tab', down: 'ArrowDown', up: 'ArrowUp'};
const RECORD_MENU_TARGET = '.record-image-button, .history-file-link';
let recordMenu = null;
let fileStatusTimer;

function showFileStatus(message='') {
  clearTimeout(fileStatusTimer);
  fileActionStatus.textContent = message;
  fileActionStatus.hidden = !message;
  if (message) fileStatusTimer = setTimeout(() => showFileStatus(), 4000);
}
function closeRecordMenu(restoreFocus=false) {
  if (!recordMenu) return;
  if (restoreFocus) recordMenu.source.focus({preventScroll: true});
  recordContextMenu.hidden = true;
  recordMenu = null;
}
function fileAction(source, action) {
  return post('/api/files', {key: source.dataset.fileKey, action});
}
async function openFile(source, action) {
  const version = state.detailVersion;
  closeRecordMenu(true);
  showFileStatus();
  try {
    await fileAction(source, action);
  } catch (error) {
    if (dialog.open && version === state.detailVersion) showFileStatus(error.message);
  }
}
async function showRecordMenu(source, x, y) {
  closeRecordMenu();
  showFileStatus();
  const request = {source};
  recordMenu = request;
  const file = Boolean(source.dataset.fileKey);
  if (file) {
    try {
      await fileAction(source, 'check');
    } catch (error) {
      if (recordMenu === request) {
        closeRecordMenu();
        showFileStatus(error.message);
      }
      return;
    }
    if (recordMenu !== request || !source.isConnected || !dialog.open) return;
  }
  recordContextMenu.setAttribute('aria-label', file ? '文件操作' : '图片操作');
  enlargeImage.hidden = file;
  for (const button of fileMenuButtons) button.hidden = !file;
  recordContextMenu.hidden = false;
  const maxX = document.documentElement.clientWidth - recordContextMenu.offsetWidth - MENU_INSET;
  const maxY = document.documentElement.clientHeight - recordContextMenu.offsetHeight - MENU_INSET;
  recordContextMenu.style.left = `${Math.max(MENU_INSET, Math.min(x, maxX))}px`;
  recordContextMenu.style.top = `${Math.max(MENU_INSET, Math.min(y, maxY))}px`;
  (file ? fileMenuButtons[0] : enlargeImage).focus({preventScroll: true});
}
function updateImageZoom() {
  const fit = imageZoom.value === FIT_IMAGE;
  imagePicture.classList.toggle('fit', fit);
  imagePicture.style.width = fit ? '' : `${imagePicture.naturalWidth * Number(imageZoom.value) / 100}px`;
}
function openImageViewer(source) {
  const image = source.querySelector('img');
  closeRecordMenu();
  source.focus({preventScroll: true});
  imageZoom.value = FIT_IMAGE;
  imagePicture.hidden = true;
  imagePicture.alt = image.alt;
  imageStatus.textContent = '正在加载图片…';
  imageStatus.hidden = false;
  imageViewer.showModal();
  imageStage.scrollTo(0, 0);
  imagePicture.src = image.getAttribute('src');
}
messages.addEventListener('error', event => {
  const source = event.target.closest('.record-image-button');
  if (!source) return;
  if (recordMenu?.source === source) closeRecordMenu();
  source.hidden = true;
  source.nextElementSibling.hidden = false;
}, true);
messages.addEventListener('click', event => {
  const source = event.target.closest(RECORD_MENU_TARGET);
  if (!source) return;
  if (source.dataset.fileKey) {
    event.preventDefault();
    openFile(source, 'file');
  } else {
    openImageViewer(source);
  }
});
messages.addEventListener('auxclick', event => {
  if (event.target.closest('.history-file-link')) event.preventDefault();
});
messages.addEventListener('contextmenu', event => {
  const source = event.target.closest(RECORD_MENU_TARGET);
  if (!source) return;
  event.preventDefault();
  showRecordMenu(source, event.clientX, event.clientY);
});
messages.addEventListener('keydown', event => {
  const source = event.target.closest(RECORD_MENU_TARGET);
  if (!source || (event.key !== MENU_KEYS.contextMenu && !(event.shiftKey && event.key === MENU_KEYS.f10))) return;
  event.preventDefault();
  const rect = source.getBoundingClientRect();
  showRecordMenu(source, rect.left, rect.bottom);
});
recordContextMenu.addEventListener('keydown', event => {
  if (event.key === MENU_KEYS.escape) {
    event.preventDefault();
    closeRecordMenu(true);
  } else if (event.key === MENU_KEYS.tab) {
    closeRecordMenu(true);
  } else if (event.key === MENU_KEYS.down || event.key === MENU_KEYS.up) {
    event.preventDefault();
    const buttons = [...recordContextMenu.querySelectorAll('button:not([hidden])')];
    const step = event.key === MENU_KEYS.down ? 1 : -1;
    buttons[(buttons.indexOf(event.target) + step + buttons.length) % buttons.length].focus({preventScroll: true});
  }
});
enlargeImage.addEventListener('click', () => {
  if (recordMenu) openImageViewer(recordMenu.source);
});
for (const button of fileMenuButtons) {
  button.addEventListener('click', () => {
    if (recordMenu) openFile(recordMenu.source, button.dataset.fileAction);
  });
}
document.addEventListener('pointerdown', event => {
  if (recordMenu && !recordContextMenu.contains(event.target)) closeRecordMenu(!recordContextMenu.hidden);
});
dialog.addEventListener('wheel', () => closeRecordMenu(true), {passive: true});
window.addEventListener('resize', () => closeRecordMenu(true));
dialog.addEventListener('close', () => {
  closeRecordMenu();
  showFileStatus();
  if (imageViewer.open) imageViewer.close();
});
$('#close-image-viewer').addEventListener('click', () => imageViewer.close());
imageViewer.addEventListener('click', event => {
  if (event.target !== imageViewer) return;
  const rect = imageViewer.getBoundingClientRect();
  if (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom) imageViewer.close();
});
imageViewer.addEventListener('close', () => {
  if (!imageViewer.open) imagePicture.removeAttribute('src');
});
imageZoom.addEventListener('change', updateImageZoom);
imagePicture.addEventListener('load', () => {
  updateImageZoom();
  imageStatus.hidden = true;
  imagePicture.hidden = false;
});
imagePicture.addEventListener('error', () => {
  imagePicture.hidden = true;
  imageStatus.textContent = '图片暂不可用';
  imageStatus.hidden = false;
});
const conversation = $('#conversation');
const showTools = $('#show-tools');
const detailFind = $('#detail-find');
const detailFindToggle = $('#toggle-detail-find');
const detailFindQuery = $('#detail-find-query');
const detailFindStatus = $('#detail-find-status');
const detailFindPrevious = $('#detail-find-prev');
const detailFindNext = $('#detail-find-next');
const FIND_MATCH = 'detail-find-match';
const FIND_ACTIVE = 'detail-find-active';
const FIND_DELAY_MS = 150;
const FIND_KEYS = {find: 'f', enter: 'Enter', escape: 'Escape'};
const FIND_BLOCKS = '.prose :is(p, h2, h3, h4, li, blockquote, th, td, .code-wrap pre), .tool > summary, .tool[open] .tool-output, .message .raw-json[open] > pre, .tool[open] .raw-json[open] > pre';
let findTimer;
let findVersion = 0;
let findQuery = '';
let findMatches = [];
let findIndex = 0;

function detailFindRanges(block, pattern) {
  const walker = document.createTreeWalker(block, NodeFilter.SHOW_TEXT | NodeFilter.SHOW_ELEMENT, {
    acceptNode(node) {
      if (node.nodeType === Node.TEXT_NODE || node.tagName === 'BR') return NodeFilter.FILTER_ACCEPT;
      return node.hidden ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_SKIP;
    }
  });
  const textNodes = [];
  let text = '';
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    if (node.nodeType === Node.TEXT_NODE) {
      if (node.length) textNodes.push({node, start: text.length, end: text.length + node.length});
      text += node.data;
    } else {
      text += '\n';
    }
  }
  const ranges = [];
  let nodeIndex = 0;
  for (const match of text.matchAll(pattern)) {
    const start = match.index;
    const end = start + match[0].length;
    while (textNodes[nodeIndex].end <= start) nodeIndex++;
    const first = textNodes[nodeIndex];
    while (textNodes[nodeIndex].end < end) nodeIndex++;
    const last = textNodes[nodeIndex];
    const range = document.createRange();
    range.setStart(first.node, start - first.start);
    range.setEnd(last.node, end - last.start);
    ranges.push(range);
  }
  return ranges;
}

function clearDetailFindMatches() {
  CSS.highlights.delete(FIND_MATCH);
  CSS.highlights.delete(FIND_ACTIVE);
  findMatches = [];
  findIndex = 0;
  detailFindPrevious.disabled = true;
  detailFindNext.disabled = true;
}

function revealDetailFindMatch(range) {
  const inner = range.startContainer.parentElement.closest('pre, table');
  for (const area of inner ? [inner, conversation] : [conversation]) {
    const match = range.getBoundingClientRect();
    const bounds = area.getBoundingClientRect();
    const left = match.left < bounds.left || match.right > bounds.right ? match.left - bounds.left - area.clientWidth / 3 : 0;
    const top = match.top < bounds.top || match.bottom > bounds.bottom ? match.top - bounds.top - area.clientHeight / 3 : 0;
    if (left || top) area.scrollBy({left, top, behavior: 'instant'});
  }
}

function selectDetailFindMatch(index, reveal) {
  findIndex = index;
  const range = findMatches[index];
  const active = new Highlight(range);
  active.priority = 1;
  CSS.highlights.set(FIND_ACTIVE, active);
  detailFindStatus.textContent = `第 ${index + 1} / ${findMatches.length} 处`;
  if (reveal) revealDetailFindMatch(range);
}

async function refreshDetailFind(version) {
  const query = detailFindQuery.value;
  const oldMatch = query === findQuery ? findMatches[findIndex] : null;
  clearDetailFindMatches();
  detailFindStatus.textContent = '';
  detailFindStatus.title = '';
  if (!query.trim()) return;

  let partial = false;
  if (state.detailBusy || state.more) {
    detailFindStatus.textContent = '正在载入完整会话…';
    try {
      if (state.detailBusy) await state.detailRequest;
      if (version !== findVersion) return;
      if (state.more) await loadDetail(true);
    } catch {
      partial = true;
    }
    if (version !== findVersion) return;
  }

  findQuery = query;
  const pattern = new RegExp(literalPattern(query), 'giu');
  for (const block of messages.querySelectorAll(FIND_BLOCKS)) {
    if (!showTools.checked && block.closest('.process')) continue;
    for (const range of detailFindRanges(block, pattern)) findMatches.push(range);
  }
  if (findMatches.length) {
    const matches = new Highlight();
    for (const range of findMatches) matches.add(range);
    CSS.highlights.set(FIND_MATCH, matches);
    const oldIndex = oldMatch ? findMatches.findIndex(range =>
      range.startContainer === oldMatch.startContainer && range.startOffset === oldMatch.startOffset) : -1;
    detailFindPrevious.disabled = false;
    detailFindNext.disabled = false;
    selectDetailFindMatch(Math.max(oldIndex, 0), oldIndex < 0);
  } else {
    detailFindStatus.textContent = '未找到匹配';
  }
  detailFindStatus.title = partial ? '部分会话内容加载失败，仅查找已加载内容' : '';
}

function scheduleDetailFind() {
  if (detailFind.hidden) return;
  clearTimeout(findTimer);
  const version = ++findVersion;
  findTimer = setTimeout(() => refreshDetailFind(version), FIND_DELAY_MS);
}

function closeDetailFind() {
  if (detailFind.hidden) return;
  clearTimeout(findTimer);
  findVersion++;
  detailFind.hidden = true;
  detailFindToggle.setAttribute('aria-expanded', 'false');
  clearDetailFindMatches();
}

function openDetailFind() {
  closeRecordMenu();
  detailFind.hidden = false;
  detailFindToggle.setAttribute('aria-expanded', 'true');
  detailFindQuery.focus();
  detailFindQuery.select();
  scheduleDetailFind();
}

function stepDetailFind(offset) {
  if (!findMatches.length || detailFindQuery.value !== findQuery) return;
  const count = findMatches.length;
  selectDetailFindMatch((findIndex + offset + count) % count, true);
}

detailFindToggle.addEventListener('click', () => {
  if (detailFind.hidden) openDetailFind();
  else closeDetailFind();
});
$('#close-detail-find').addEventListener('click', () => {
  closeDetailFind();
  detailFindToggle.focus();
});
detailFindQuery.addEventListener('input', event => {
  if (!event.isComposing) scheduleDetailFind();
});
detailFindQuery.addEventListener('compositionend', scheduleDetailFind);
detailFindQuery.addEventListener('keydown', event => {
  if (!event.isComposing && event.key === FIND_KEYS.enter) {
    event.preventDefault();
    stepDetailFind(event.shiftKey ? -1 : 1);
  }
});
detailFind.addEventListener('submit', event => event.preventDefault());
detailFindPrevious.addEventListener('click', () => stepDetailFind(-1));
detailFindNext.addEventListener('click', () => stepDetailFind(1));
messages.addEventListener('toggle', scheduleDetailFind, true);
document.addEventListener('keydown', event => {
  if (event.defaultPrevented || !dialog.open || imageViewer.open) return;
  if ((event.ctrlKey || event.metaKey) && !event.altKey && event.key.toLowerCase() === FIND_KEYS.find) {
    event.preventDefault();
    openDetailFind();
  } else if (!detailFind.hidden && event.key === FIND_KEYS.escape) {
    event.preventDefault();
    closeDetailFind();
    detailFindToggle.focus();
  }
});

function updateExportButton() {
  exportButton.disabled = state.detailBusy || state.exporting || !state.items.length;
}
function loadDetail(all=false) {
  if (!state.detailBusy) state.detailRequest = fetchDetail(all);
  return state.detailRequest;
}
async function fetchDetail(all) {
  state.detailBusy=true;const version=state.detailVersion;$('#load-more').disabled=true;$('#load-all').disabled=true;updateExportButton();
  try {
    do {
      const data=await api('/api/thread',{id:state.detail.id,after:state.cursor,limit:60});if(version!==state.detailVersion)return;
      state.detail=data.thread;state.cursor=data.next_cursor;state.more=data.has_more;
      $('#detail-title').textContent=data.thread.title;$('#detail-meta').textContent=[data.thread.project_name, data.thread.model||'未记录模型',data.thread.archived?'已归档':'未归档','更新于 '+formatTime(data.thread.updated_at)].join(' · ');
      renderItems(data.items);$('#detail-state').hidden=true;
      $('#loaded-count').textContent=`已加载 ${state.items.length} 条记录${state.more?'':' · 已全部加载'}`;
      $('#load-more').hidden=!state.more;$('#load-all').hidden=!state.more;
      if(all&&state.more){$('#loaded-count').textContent+= ' · 正在加载全部…';await new Promise(resolve=>setTimeout(resolve,0));}
    }while(all&&state.more&&version===state.detailVersion);
    if(!state.items.length){$('#detail-state').hidden=false;$('#detail-state').textContent='此会话暂无消息记录。';}
  }catch(error){
    if(version===state.detailVersion){
      $('#detail-state').hidden=false;
      const unavailable=error.status===HTTP_NOT_FOUND;
      $('#detail-state').className='state-box '+(unavailable?'unavailable':'error');
      $('#detail-state').textContent=error.message;
      if(unavailable){
        state.more=false;
        $('#load-more').hidden=true;$('#load-all').hidden=true;
        if(!state.items.length)$('#detail-title').textContent='会话正文暂不可用';
        $('#loaded-count').textContent='正文不可用，可返回继续查询其他会话';
      }
      throw error;
    }
  }
  finally{if(version===state.detailVersion){state.detailBusy=false;$('#load-more').disabled=false;$('#load-all').disabled=false;updateExportButton();}}
}
async function openDetail(id) {
  state.detailVersion++;state.detail={id};state.items=[];state.cursor=-1;state.more=true;state.detailBusy=false;
  closeRecordMenu();
  showFileStatus();
  closeDetailFind();
  detailFindQuery.value = '';
  showExportResult();
  $('#messages').replaceChildren();$('#detail-title').textContent='正在加载会话…';$('#detail-meta').textContent='';$('#loaded-count').textContent='';$('#detail-state').className='state-box';$('#detail-state').textContent='正在读取完整内容…';$('#detail-state').hidden=false;$('#load-more').hidden=false;$('#load-all').hidden=false;
  if(!dialog.open)dialog.showModal();$('#conversation').scrollTop=0;
  history.replaceState(null,'',location.pathname+location.search+'#thread='+encodeURIComponent(id));
  await loadDetail().catch(()=>{});
}
function closeDetail(){dialog.close();}
dialog.addEventListener('close',()=>{state.detailVersion++;state.detailBusy=false;closeDetailFind();showExportResult();history.replaceState(null,'',location.pathname+location.search);});
$('#close-detail').addEventListener('click',closeDetail);
dialog.addEventListener('click',event=>{if(event.target===dialog){const rect=dialog.getBoundingClientRect();if(event.clientX<rect.left||event.clientX>rect.right||event.clientY<rect.top||event.clientY>rect.bottom)closeDetail();}});
showTools.addEventListener('change', () => {
  messages.classList.toggle('hide-tools', !showTools.checked);
  scheduleDetailFind();
});
$('#load-more').addEventListener('click',()=>loadDetail().catch(()=>{}));$('#load-all').addEventListener('click',()=>loadDetail(true).catch(()=>{}));
function imageMarker(markers, url) {
  if (!markers.has(url)) {
    const bytes = crypto.getRandomValues(new Uint8Array(16));
    const id = Array.from(bytes, byte => byte.toString(16).padStart(2, '0')).join('');
    markers.set(url, 'codex-history-image-' + id);
  }
  return markers.get(url);
}
function markdownWithImages(item, markers) {
  const text = textOf(item);
  const images = imagesOf(item);
  const positions = [];
  for (const image of inlineImagePlacements(text, images)) {
    const {markup, source, start_utf16: start} = image;
    const opening = markup.match(MARKDOWN_IMAGE_START)?.[0];
    if (!opening || !source || !markup.startsWith(source, opening.length)) continue;
    const offset = start + opening.length;
    positions.push({start: offset, end: offset + source.length, url: image.url});
  }
  let body = text;
  let boundary = text.length;
  const linked = new Set();
  for (const position of positions) {
    if (position.end > boundary) continue;
    body = body.slice(0, position.start) + imageMarker(markers, position.url) + body.slice(position.end);
    linked.add(position.url);
    boundary = position.start;
  }
  const attachments = [];
  for (const image of images) {
    if (linked.has(image.url)) continue;
    const alt = String(image.alt || '会话图片').replace(/[\r\n]+/g, ' ').replace(/[\\[\]]/g, '\\$&');
    attachments.push(`![${alt}](${imageMarker(markers, image.url)})`);
    linked.add(image.url);
  }
  return [body, ...attachments].filter(Boolean).join('\n\n');
}
function buildMarkdownExport(includeTools) {
  const items = includeTools ? state.items : state.items.filter(item => !isProcessItem(item));
  const markers = new Map();
  const sections = items.map(item => {
    const kind = item.item_type;
    const author = kind === MESSAGE_TYPES.user ? '用户' : kind === MESSAGE_TYPES.agent ? 'Codex' : toolNames[kind] || kind;
    return `## ${author}\n\n${markdownWithImages(item, markers)}`;
  });
  const {id, title, project_name: project} = state.detail;
  const filename = `${title || '会话'}.md`;
  const text = `\ufeff# ${title}\n\n项目：${project}\n\n会话 ID：${id}\n\n${sections.join('\n\n---\n\n')}`;
  const images = Array.from(markers, ([url, marker]) => ({url, marker}));
  return {filename, text, images};
}
function showExportResult(kind='', message='', result=null) {
  state.exportResult = result;
  const panel = $('#export-result');
  const path = $('#export-path');
  panel.dataset.kind = kind;
  panel.hidden = !kind;
  $('#export-status').textContent = message;
  path.textContent = result?.path || '';
  path.hidden = !result?.path;
  exportActions.hidden = !result?.export_id;
  for (const button of exportActions.querySelectorAll('button')) button.disabled = false;
  $('#export-action-feedback').hidden = true;
}
exportButton.addEventListener('click', async () => {
  if (exportButton.disabled) return;
  const version = state.detailVersion;
  state.exporting = true;
  updateExportButton();
  showExportResult('pending', '正在导出 Markdown…');
  try {
    if (state.more) await loadDetail(true);
    if (version !== state.detailVersion || !dialog.open) return;
    if (state.more || !state.items.length) throw new Error('会话记录未完整加载');
    const payload = buildMarkdownExport($('#show-tools').checked);
    const bridge = window.pywebview?.api;
    const result = bridge?.export_markdown
      ? await bridge.export_markdown(payload.filename, payload.text, payload.images)
      : await post('/api/exports', payload);
    if (version !== state.detailVersion || !dialog.open) return;
    if (result?.saved === false) {
      showExportResult('cancelled', '已取消导出');
    } else if (result?.saved && result.export_id) {
      showExportResult('success', 'Markdown 导出成功', result);
    } else {
      throw new Error('未收到保存结果');
    }
  } catch (error) {
    if (version === state.detailVersion && dialog.open) {
      showExportResult('error', '导出失败：' + (error.message || String(error)));
    }
  } finally {
    state.exporting = false;
    updateExportButton();
  }
});
exportActions.addEventListener('click', async event => {
  const button = event.target.closest('[data-export-action]');
  const result = state.exportResult;
  if (!button || button.disabled || !result?.export_id) return;
  const action = button.dataset.exportAction;
  const buttons = exportActions.querySelectorAll('button');
  const feedback = $('#export-action-feedback');
  feedback.hidden = true;
  for (const control of buttons) control.disabled = true;
  try {
    const bridge = window.pywebview?.api;
    const opened = bridge?.open_export
      ? await bridge.open_export(result.export_id, action)
      : await post('/api/exports/open', {export_id: result.export_id, action});
    if (!opened?.opened) throw new Error('未收到打开结果');
  } catch (error) {
    if (result === state.exportResult) {
      feedback.textContent = button.textContent + '失败：' + (error.message || String(error));
      feedback.hidden = false;
    }
  } finally {
    if (result === state.exportResult) {
      for (const control of buttons) control.disabled = false;
    }
  }
});
form.addEventListener('submit',event=>{event.preventDefault();search(true);});form.addEventListener('reset',()=>setTimeout(()=>search(true),0));
$('#page-size').addEventListener('change',event=>{state.pageSize=Number(event.target.value);search(true);});
$('#page-buttons').addEventListener('click',event=>{const button=event.target.closest('[data-page]');if(!button||button.disabled)return;state.page=Number(button.dataset.page);search();$('.results-panel').scrollIntoView({behavior:'smooth',block:'start'});});
$('#results').addEventListener('click',event=>{const button=event.target.closest('[data-thread]');if(button)openDetail(button.dataset.thread);});
async function loadProjects(){const selected=form.elements.project.value;const projects=await api('/api/projects');$('#project').innerHTML='<option value="">全部项目</option>'+projects.map(project=>'<option value="'+escapeHTML(project.key)+'" title="'+escapeHTML(project.path)+'">'+escapeHTML(project.name)+' · '+project.count+'</option>').join('');form.elements.project.value=selected;}
$('#refresh').addEventListener('click',async()=>{try{await loadProjects();await search(true);}catch(error){notify(error.message);}});
async function init(){
  const params=new URLSearchParams(location.search);
  try{await loadProjects();for(const [key,value] of params){const element=form.elements.namedItem(key);if(element){if(element.type==='checkbox')element.checked=value==='1';else element.value=value;}}
    state.page=Math.max(1,Number(params.get('page'))||1);state.pageSize=[10,20,50,100].includes(Number(params.get('page_size')))?Number(params.get('page_size')):20;$('#page-size').value=state.pageSize;state.query=currentParams();await search();
    const id=new URLSearchParams(location.hash.slice(1)).get('thread');if(id)openDetail(id);
  }catch(error){$('#list-state').className='state-box error';$('#list-state').textContent=error.message;}
}
window.addEventListener('pywebviewready',()=>{$('#local-mode').textContent='桌面 · 本地只读';});
setInterval(async()=>{try{const status=await api('/api/status');updateStatus(status);if(state.indexWasRunning&&!status.running&&state.query?.content)search();state.indexWasRunning=status.running;}catch(error){$('#index-status').classList.remove('ready');$('#index-status').classList.add('error');$('#index-status').textContent='无法连接本地服务，请重新打开工具或确认服务仍在运行。';}},4000);
init();
