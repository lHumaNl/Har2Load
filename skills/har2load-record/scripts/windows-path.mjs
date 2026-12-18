// Node-only checks for a trusted local project, independent of volume type.
import fs from 'node:fs';

const DEVICE = /^(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|CLOCK\$|(?:COM|LPT)[0-9¹²³]) *(?:\.|$)/i;
const unsafe = () => Object.assign(new Error('UNSAFE_WINDOWS_PATH'), {code:'UNSAFE_WINDOWS_PATH'});

export function legalWindowsPart(part) {
  return part && !/[<>:"/\\|?*\x00-\x1f\p{Cs}]/u.test(part) &&
    !/[. ]$/.test(part) && !DEVICE.test(part);
}

export function windowsPathStat(name, kind) {
  if (typeof name !== 'string' || name.length > 32767 || !/^[a-z]:\\/i.test(name) ||
      !['directory','file'].includes(kind)) throw unsafe();
  const parts = name.slice(3).split('\\');
  if (!parts.every(legalWindowsPart)) throw unsafe();

  try {
    // Walk from the root, never through an ancestor reported as a junction
    // or symlink. Exact canonical spelling also rejects redirected aliases.
    let prefix = name.slice(0,3);
    for (const part of parts) {
      const parent = fs.lstatSync(prefix,{bigint:true});
      if (parent.isSymbolicLink() || !parent.isDirectory()) throw unsafe();
      prefix += (prefix.length === 3 ? '' : '\\') + part;
    }
    const leaf = fs.lstatSync(name,{bigint:true});
    if (leaf.isSymbolicLink() || !(kind === 'file' ? leaf.isFile() : leaf.isDirectory())) throw unsafe();
    const canonical = fs.realpathSync.native(name);
    if (canonical[0].toUpperCase() !== name[0].toUpperCase() ||
        canonical.slice(1) !== name.slice(1)) throw unsafe();
    return leaf;
  } catch { throw unsafe(); } // Never disclose a path in CLI errors.
}
