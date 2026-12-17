'use strict';
const fs = require('node:fs');
const path = require('node:path');

// Shared transfer of an already verified in-page PDF buffer. Authentication
// remains in the publisher tab; only PDF bytes cross the local connection.
async function savePdfBuffer(worker, session, key, size, output, remaining) {
  const temporary = `${output}.part-${process.pid}-${Date.now()}`;
  fs.mkdirSync(path.dirname(output), { recursive: true });
  try {
    const file = fs.openSync(temporary, 'wx');
    try {
      for (let offset = 0; offset < size; offset += 1024 * 1024) {
        remaining();
        const end = Math.min(offset + 1024 * 1024, size);
        const chunk = await worker.evaluate(`/*litgraph:pdf-chunk*/(()=>{const b=window[${JSON.stringify(key)}].subarray(${offset},${end});let s='';for(let j=0;j<b.length;j+=32768)s+=String.fromCharCode(...b.subarray(j,j+32768));return btoa(s)})()`, session, remaining);
        const bytes = Buffer.from(chunk, 'base64');
        if (bytes.length !== end - offset) throw new Error('pdf_chunk_incomplete');
        fs.writeSync(file, bytes);
      }
    } finally { fs.closeSync(file); }
    remaining();
    fs.copyFileSync(temporary, output, fs.constants.COPYFILE_EXCL);
  } finally { if (fs.existsSync(temporary)) fs.unlinkSync(temporary); }
}
module.exports = { savePdfBuffer };
