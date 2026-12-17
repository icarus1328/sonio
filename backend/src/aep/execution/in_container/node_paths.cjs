// Loaded before every Node program that runs in a container of Sonio.
//
// To find where a link leads, Node asks Windows about every folder above a file, up to the drive. A container may not
// do that, so nothing would start. Windows itself can answer the question for a file that may be opened.
//
// Packages are links to the project. Their place in the copy is returned, so that every package exists only once.
"use strict";
const fs = require("node:fs");
const { syncBuiltinESMExports } = require("node:module");

const [from, to] = (process.env.SONIO_LINKS || "|").split("|");
const native = fs.realpathSync.native;
const nativeLater = fs.realpath.native;

function inCopy(found) {
  if (from && typeof found === "string" && found.toLowerCase().startsWith(`${from.toLowerCase()}\\`)) {
    return to + found.slice(from.length);
  }
  return found;
}

function realpathSync(path, options) {
  return inCopy(native(path, typeof options === "string" ? options : options?.encoding));
}
function realpath(path, options, callback = options) {
  const encoding = typeof options === "string" ? options : options?.encoding;
  nativeLater(path, encoding, (error, found) => callback(error, error ? undefined : inCopy(found)));
}
realpathSync.native = realpathSync;
realpath.native = realpath;
fs.realpathSync = realpathSync;
fs.realpath = realpath;
const promised = fs.promises.realpath;
fs.promises.realpath = async (path, options) => inCopy(await promised(path, options));
syncBuiltinESMExports();
