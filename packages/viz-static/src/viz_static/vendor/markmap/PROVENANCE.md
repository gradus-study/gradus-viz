# Provenance of the vendored markmap bundles

Browser bundles served as public files (`/viz-public/vizstatic/<version>/markmap/`) so that mindmap
products make no external request. Fetched with `npm pack <name>@<version> --ignore-scripts` from
the official npm registry (https://registry.npmjs.org), integrity and shasum checked against
`npm view` and recomputed from the downloaded tarballs. No script of any package was
executed.

| Local file | Package | Version | File in tarball | Licence (package.json) | tarball sha512 integrity | tarball shasum (sha1) |
|---|---|---|---|---|---|---|
| `d3.min.js` | d3 | 7.9.1 | `dist/d3.min.js` | ISC | `sha512-mz88VdFCKJXk3luX1GUmTBhidmxUIQpkq81Ms3y20/k+DvFJn9rF+VRVIbjHBbD5PD+KwlRAZ90sueprzawEyA==` | `c0701f628e4d37669ccba18d7414204a0c6fd398` |
| `markmap-view.js` | markmap-view | 0.16.0 | `dist/browser/index.js` | MIT | `sha512-JOiSEThs8B4bAP9E6rcCWOz2SsMwCBFaR76wLARRVb04C/qLiLmvrm675kNPq4lRBAwtugHCYvjG0otpSlB4Cw==` | `8d4f7e0c9e1ee19a271746dc2dabca11163fb486` |
| `markmap-lib.js` | markmap-lib | 0.16.0 | `dist/browser/index.iife.js` | MIT | `sha512-0UxlLYUiGZ4oJbOYu5GHNHy9Rqt9e/DRu2iWvTHl73YPOEHV21ccaU+rmjQMkgnRabYManX8wRlgO4WocemxUQ==` | `8a04f60308b3b1bfc48b1ce2dc7857b4a95d025d` |

Licence files: `LICENSE-d3`, `LICENSE-markmap-view`, `LICENSE-markmap-lib` are the `LICENSE` files of
the tarballs. markmap-autoloader (0.16.0) is not used: it loads its dependencies from a public CDN
at run time.

File sha256 (as vendored):

- `d3.min.js` 31959f028dde7818dc1418ec3c50dbdb2774cfafadedbc1a2431d235867238f6
- `markmap-view.js` 8674009795ff871abbae7e23ed5de7095bf32ebc51419f5e0a15efce598cab7b
- `markmap-lib.js` ff4395643aab470252276329af1a8b886638909477a1c2b27aa467a29d11a9cd

## Licence texts of inlined libraries

`THIRD_PARTY_LICENSES.txt` holds the LICENSE text of each library inlined in `markmap-lib.js` /
`markmap-view.js`, taken from that package's official npm tarball (`npm pack <name>@<version>
--ignore-scripts`; integrity recomputed and equal to `npm view`). Inlined versions: js-yaml 4.1.0,
@gera2ld/jsx-dom 2.2.2 and d3-flextree 2.1.2 are confirmed by banners or metadata in the bundles;
the rest are the versions resolved from the dependency ranges of markmap-lib/markmap-view 0.16.0
(not visible in the bundles). boolbase 1.0.0 has no LICENSE file in its tarball; its entry quotes
the package.json metadata (ISC, Felix Boehm).

| package | version | licence | tarball sha512 integrity | shasum (sha1) |
|---|---|---|---|---|
| boolbase | 1.0.0 | ISC | `sha512-JZOSA7Mo9sNGB8+UjSgzdLtokWAky1zbztM3WRLCbZ70/3cTANmQmOdR7y2g+J0e2WXywy1yS468tY+IruqEww==` | `68dff5fbe60c51eb37725ea9e3ed310dcc1e776e` |
| cheerio | 1.0.0-rc.12 | MIT | `sha512-VqR8m68vM46BNnuZ5NtnGBKIE/DfN0cRIzg9n40EIq9NOv90ayxLBXA8fXC5gquFRGJSTRqBq25Jt2ECLR431Q==` | `788bf7466506b1c6bf5fae51d24a2c4d62e47683` |
| cheerio-select | 2.1.0 | BSD-2-Clause | `sha512-9v9kG0LvzrlcungtnJtpGNxY+fzECQKhK4EGJX2vByejiMX84MFNQw4UxPJl3bFbTMw+Dfs37XaIkCwTZfLh4g==` | `4d8673286b8126ca2a8e42740d5e3c4884ae21b4` |
| css-select | 5.2.2 | BSD-2-Clause | `sha512-TizTzUddG/xYLA3NXodFM0fSbNizXjOKhqiQQwvhlspadZokn1KDy0NZFS0wuEubIYAV5/c1/lAr0TaaFXEXzw==` | `01b6e8d163637bb2dd6c982ca4ed65863682786e` |
| css-what | 6.2.2 | BSD-2-Clause | `sha512-u/O3vwbptzhMs3L1fQE82ZSLHQQfto5gyZzwteVIEyeaY5Fc7R4dapF/BvRoSYFeqfBk4m0V1Vafq5Pjv25wvA==` | `cdcc8f9b6977719fdfbd1de7aec24abf756b9dea` |
| d3-flextree | 2.1.2 | WTFPL | `sha512-gJiHrx5uTTHq44bjyIb3xpbmmdZcWLYPKeO9EPVOq8EylMFOiH2+9sWqKAiQ4DcFuOZTAxPOQyv0Rnmji/g15A==` | `1f0419f4e6c972e096dd884627a87b6b38e7ba73` |
| dom-serializer | 2.0.0 | MIT | `sha512-wIkAryiqt/nV5EQKqQpo3SToSOV9J0DnbJqwK7Wv/Trc92zIAYZ4FlMu+JPFW1DfGFt81ZTCGgDEabffXeLyJg==` | `e41b802e1eedf9f6cae183ce5e622d789d7d8e53` |
| domelementtype | 2.3.0 | BSD-2-Clause | `sha512-OLETBj6w0OsagBwdXnPdN0cnMfF9opN69co+7ZrbfPGrdpPVNBUj02spi6B1N7wChLQiPn4CSH/zJvXw56gmHw==` | `5c45e8e869952626331d7aab326d01daf65d589d` |
| domhandler | 5.0.3 | BSD-2-Clause | `sha512-cgwlv/1iFQiFnU96XXgROh8xTeetsnJiDsTc7TYCLFd9+/WNkIqPTxiM/8pSd8VIrhXGTf1Ny1q1hquVqDJB5w==` | `cc385f7f751f1d1fc650c21374804254538c7d31` |
| domutils | 3.2.2 | BSD-2-Clause | `sha512-6kZKyUajlDuqlHKVX1w7gyslj9MPIXzIFiz/rGu35uC1wMi+kMhQwGhl4lt9unC9Vb9INnY9Z3/ZA3+FhASLaw==` | `edbfe2b668b0c1d97c24baf0f1062b132221bc78` |
| entities | 4.5.0 | BSD-2-Clause | `sha512-V0hjH4dGPh9Ao5p0MoRY6BVqtwCjhz6vI5LT8AJ55H+4g9/4vbHx1I54fS0XuclLhDHArPQCiMjDxjaL8fPxhw==` | `5d268ea5e7113ec74c4d033b79ea5a35a488fb48` |
| @gera2ld/jsx-dom | 2.2.2 | ISC | `sha512-EOqf31IATRE6zS1W1EoWmXZhGfLAoO9FIlwTtHduSrBdud4npYBxYAkv8dZ5hudDPwJeeSjn40kbCL4wAzr8dA==` | `38bf7174cb90e0b1c327c332555ad975c2922e5c` |
| htmlparser2 | 8.0.2 | MIT | `sha512-GYdjWKDkbRLkZ5geuHs5NY1puJ+PXwP7+fHPRz06Eirsb9ugf6d8kkXav6ADhcODhFFPMIXyxkxSuMf3D6NCFA==` | `f002151705b383e62433b5cf466f5b716edaec21` |
| js-yaml | 4.1.0 | MIT | `sha512-wpxZs9NoxZaJESJGIZTyDEaYpl0FKSA+FB9aJiyemKhMwkxQg63h4T1KJgUGHpTqPDNRcmmYLugrRjJlBtWvRA==` | `c1fb65f8f5017901cdd2c951864ba18458a10602` |
| markmap-common | 0.16.0 | MIT | `sha512-q3nlNDMKuWXTm3VwZFY9V5zteL/+iBLZanUK5vS+e26bUbzTSG5VtAzsyJbmgJm1WhwmIIAxbXEnp6JdvtTduA==` | `63a9fd6924c71600411fba6f3c6151323ccf3320` |
| markmap-html-parser | 0.16.0 | MIT | `sha512-TzPx/9zXiij5ykr2EDUwNyWMEcPRNnPn2gzn39VbNKDj3Sccym+hM0veRvjYGSrUW//72de7VwItkacf2W6sYQ==` | `4df5b5d3e5f7ff87ad094e174dbdb907b857e5ed` |
| npm2url | 0.2.4 | MIT | `sha512-arzGp/hQz0Ey+ZGhF64XVH7Xqwd+1Q/po5uGiBbzph8ebX6T0uvt3N7c1nBHQNsQVykQgHhqoRTX7JFcHecGuw==` | `50a4fa97eb1a39882cb598a1e92775a1f27a7910` |
| nth-check | 2.1.1 | BSD-2-Clause | `sha512-lqjrjmaOoAnWfMmBPL+XNnynZh2+swxiX3WUE0s4yEHI6m+AwrK2UZOimIRl3X/4QctVqS8AiZjFqyOGrMXb/w==` | `c9eab428effce36cd6b92c924bdb000ef1f1ed1d` |
| parse5 | 7.3.0 | MIT | `sha512-IInvU7fabl34qmi9gY8XOVxhYyMyuH2xUNpb2q8/Y+7552KlejkRvqvD19nMoUW/uQGGbqNpA6Tufu5FL5BZgw==` | `d7e224fa72399c7a175099f45fc2ad024b05ec05` |
| parse5-htmlparser2-tree-adapter | 7.1.0 | MIT | `sha512-ruw5xyKs6lrpo9x9rCZqZZnIUntICjQAd0Wsmp396Ul9lN/h+ifgVV1x1gZHi8euej6wTfpqX8j+BFQxF0NS/g==` | `b5a806548ed893a43e24ccb42fbb78069311e81b` |
| remarkable | 2.0.1 | MIT | `sha512-YJyMcOH5lrR+kZdmB0aJJ4+93bEojRZ1HGDn9Eagu6ibg7aVZhc3OWbbShRid+Q5eAfsEqWxpe+g5W5nYNfNiA==` | `280ae6627384dfb13d98ee3995627ca550a12f31` |
| remarkable-katex | 1.2.1 | MIT | `sha512-Y1VquJBZnaVsfsVcKW2hmjT+pDL7mp8l5WAVlvuvViltrdok2m1AIKmJv8SsH+mBY84PoMw67t3kTWw1dIm8+g==` | `ffb664372b5f3199b2973a2e0a64e8a8f0ee7f20` |
| plotly.js (LICENSE only) | 4.0.0 | MIT | `sha512-HegSI/5zMSl0vqGfGubSaPgWviSMsIsCI8WjLjCh4W2WOgSfVl2LZ+qbzrRvdshxqUAXAwUnLp45jQ3ph3tzxw==` | `2c46ce84c76b21cf1227961466b2bddd2397dc00` |

The last row is not a bundled library: it is the source of `LICENSE-plotly.js.txt` (see below).

## Licence decisions

- d3-flextree 2.1.2 (WTFPL, inlined in `markmap-view.js`): accepted as the only exception to
  the MIT/ISC/BSD/Apache-2.0 rule; the licence allows any use, and the text is in
  `THIRD_PARTY_LICENSES.txt`.
- Plotly: `plotly-<ver>.min.js` is taken from the installed Python `plotly` package
  (`plotly/package_data/plotly.min.js`). `LICENSE-plotly.js.txt` (published next to it) is the
  plotly.js MIT text from the plotly.js 4.0.0 npm tarball (sha512 in the table), not plotly.py's
  LICENSE. The Plotly file keeps its own banner and "Bundled license information" block for the
  libraries inside it (d3 v3.8.2 BSD-3, maplibre-gl 5.24.0 BSD-3, buffer, ieee754,
  polybooljs, native-promise-only and others).
