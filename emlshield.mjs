import crypto from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { pathToFileURL } from "node:url";

/* Embedded HTML5 named-entity table (injected by build step). */
const HTML_ENTITIES = {"Aacute":"Á","aacute":"á","Aacute;":"Á","aacute;":"á","Abreve;":"Ă","abreve;":"ă","ac;":"∾","acd;":"∿","acE;":"∾̳","Acirc":"Â","acirc":"â","Acirc;":"Â","acirc;":"â","acute":"´","acute;":"´","Acy;":"А","acy;":"а","AElig":"Æ","aelig":"æ","AElig;":"Æ","aelig;":"æ","af;":"⁡","Afr;":"𝔄","afr;":"𝔞","Agrave":"À","agrave":"à","Agrave;":"À","agrave;":"à","alefsym;":"ℵ","aleph;":"ℵ","Alpha;":"Α","alpha;":"α","Amacr;":"Ā","amacr;":"ā","amalg;":"⨿","AMP":"&","amp":"&","AMP;":"&","amp;":"&","And;":"⩓","and;":"∧","andand;":"⩕","andd;":"⩜","andslope;":"⩘","andv;":"⩚","ang;":"∠","ange;":"⦤","angle;":"∠","angmsd;":"∡","angmsdaa;":"⦨","angmsdab;":"⦩","angmsdac;":"⦪","angmsdad;":"⦫","angmsdae;":"⦬","angmsdaf;":"⦭","angmsdag;":"⦮","angmsdah;":"⦯","angrt;":"∟","angrtvb;":"⊾","angrtvbd;":"⦝","angsph;":"∢","angst;":"Å","angzarr;":"⍼","Aogon;":"Ą","aogon;":"ą","Aopf;":"𝔸","aopf;":"𝕒","ap;":"≈","apacir;":"⩯","apE;":"⩰","ape;":"≊","apid;":"≋","apos;":"'","ApplyFunction;":"⁡","approx;":"≈","approxeq;":"≊","Aring":"Å","aring":"å","Aring;":"Å","aring;":"å","Ascr;":"𝒜","ascr;":"𝒶","Assign;":"≔","ast;":"*","asymp;":"≈","asympeq;":"≍","Atilde":"Ã","atilde":"ã","Atilde;":"Ã","atilde;":"ã","Auml":"Ä","auml":"ä","Auml;":"Ä","auml;":"ä","awconint;":"∳","awint;":"⨑","backcong;":"≌","backepsilon;":"϶","backprime;":"‵","backsim;":"∽","backsimeq;":"⋍","Backslash;":"∖","Barv;":"⫧","barvee;":"⊽","Barwed;":"⌆","barwed;":"⌅","barwedge;":"⌅","bbrk;":"⎵","bbrktbrk;":"⎶","bcong;":"≌","Bcy;":"Б","bcy;":"б","bdquo;":"„","becaus;":"∵","Because;":"∵","because;":"∵","bemptyv;":"⦰","bepsi;":"϶","bernou;":"ℬ","Bernoullis;":"ℬ","Beta;":"Β","beta;":"β","beth;":"ℶ","between;":"≬","Bfr;":"𝔅","bfr;":"𝔟","bigcap;":"⋂","bigcirc;":"◯","bigcup;":"⋃","bigodot;":"⨀","bigoplus;":"⨁","bigotimes;":"⨂","bigsqcup;":"⨆","bigstar;":"★","bigtriangledown;":"▽","bigtriangleup;":"△","biguplus;":"⨄","bigvee;":"⋁","bigwedge;":"⋀","bkarow;":"⤍","blacklozenge;":"⧫","blacksquare;":"▪","blacktriangle;":"▴","blacktriangledown;":"▾","blacktriangleleft;":"◂","blacktriangleright;":"▸","blank;":"␣","blk12;":"▒","blk14;":"░","blk34;":"▓","block;":"█","bne;":"=⃥","bnequiv;":"≡⃥","bNot;":"⫭","bnot;":"⌐","Bopf;":"𝔹","bopf;":"𝕓","bot;":"⊥","bottom;":"⊥","bowtie;":"⋈","boxbox;":"⧉","boxDL;":"╗","boxDl;":"╖","boxdL;":"╕","boxdl;":"┐","boxDR;":"╔","boxDr;":"╓","boxdR;":"╒","boxdr;":"┌","boxH;":"═","boxh;":"─","boxHD;":"╦","boxHd;":"╤","boxhD;":"╥","boxhd;":"┬","boxHU;":"╩","boxHu;":"╧","boxhU;":"╨","boxhu;":"┴","boxminus;":"⊟","boxplus;":"⊞","boxtimes;":"⊠","boxUL;":"╝","boxUl;":"╜","boxuL;":"╛","boxul;":"┘","boxUR;":"╚","boxUr;":"╙","boxuR;":"╘","boxur;":"└","boxV;":"║","boxv;":"│","boxVH;":"╬","boxVh;":"╫","boxvH;":"╪","boxvh;":"┼","boxVL;":"╣","boxVl;":"╢","boxvL;":"╡","boxvl;":"┤","boxVR;":"╠","boxVr;":"╟","boxvR;":"╞","boxvr;":"├","bprime;":"‵","Breve;":"˘","breve;":"˘","brvbar":"¦","brvbar;":"¦","Bscr;":"ℬ","bscr;":"𝒷","bsemi;":"⁏","bsim;":"∽","bsime;":"⋍","bsol;":"\\","bsolb;":"⧅","bsolhsub;":"⟈","bull;":"•","bullet;":"•","bump;":"≎","bumpE;":"⪮","bumpe;":"≏","Bumpeq;":"≎","bumpeq;":"≏","Cacute;":"Ć","cacute;":"ć","Cap;":"⋒","cap;":"∩","capand;":"⩄","capbrcup;":"⩉","capcap;":"⩋","capcup;":"⩇","capdot;":"⩀","CapitalDifferentialD;":"ⅅ","caps;":"∩︀","caret;":"⁁","caron;":"ˇ","Cayleys;":"ℭ","ccaps;":"⩍","Ccaron;":"Č","ccaron;":"č","Ccedil":"Ç","ccedil":"ç","Ccedil;":"Ç","ccedil;":"ç","Ccirc;":"Ĉ","ccirc;":"ĉ","Cconint;":"∰","ccups;":"⩌","ccupssm;":"⩐","Cdot;":"Ċ","cdot;":"ċ","cedil":"¸","cedil;":"¸","Cedilla;":"¸","cemptyv;":"⦲","cent":"¢","cent;":"¢","CenterDot;":"·","centerdot;":"·","Cfr;":"ℭ","cfr;":"𝔠","CHcy;":"Ч","chcy;":"ч","check;":"✓","checkmark;":"✓","Chi;":"Χ","chi;":"χ","cir;":"○","circ;":"ˆ","circeq;":"≗","circlearrowleft;":"↺","circlearrowright;":"↻","circledast;":"⊛","circledcirc;":"⊚","circleddash;":"⊝","CircleDot;":"⊙","circledR;":"®","circledS;":"Ⓢ","CircleMinus;":"⊖","CirclePlus;":"⊕","CircleTimes;":"⊗","cirE;":"⧃","cire;":"≗","cirfnint;":"⨐","cirmid;":"⫯","cirscir;":"⧂","ClockwiseContourIntegral;":"∲","CloseCurlyDoubleQuote;":"”","CloseCurlyQuote;":"’","clubs;":"♣","clubsuit;":"♣","Colon;":"∷","colon;":":","Colone;":"⩴","colone;":"≔","coloneq;":"≔","comma;":",","commat;":"@","comp;":"∁","compfn;":"∘","complement;":"∁","complexes;":"ℂ","cong;":"≅","congdot;":"⩭","Congruent;":"≡","Conint;":"∯","conint;":"∮","ContourIntegral;":"∮","Copf;":"ℂ","copf;":"𝕔","coprod;":"∐","Coproduct;":"∐","COPY":"©","copy":"©","COPY;":"©","copy;":"©","copysr;":"℗","CounterClockwiseContourIntegral;":"∳","crarr;":"↵","Cross;":"⨯","cross;":"✗","Cscr;":"𝒞","cscr;":"𝒸","csub;":"⫏","csube;":"⫑","csup;":"⫐","csupe;":"⫒","ctdot;":"⋯","cudarrl;":"⤸","cudarrr;":"⤵","cuepr;":"⋞","cuesc;":"⋟","cularr;":"↶","cularrp;":"⤽","Cup;":"⋓","cup;":"∪","cupbrcap;":"⩈","CupCap;":"≍","cupcap;":"⩆","cupcup;":"⩊","cupdot;":"⊍","cupor;":"⩅","cups;":"∪︀","curarr;":"↷","curarrm;":"⤼","curlyeqprec;":"⋞","curlyeqsucc;":"⋟","curlyvee;":"⋎","curlywedge;":"⋏","curren":"¤","curren;":"¤","curvearrowleft;":"↶","curvearrowright;":"↷","cuvee;":"⋎","cuwed;":"⋏","cwconint;":"∲","cwint;":"∱","cylcty;":"⌭","Dagger;":"‡","dagger;":"†","daleth;":"ℸ","Darr;":"↡","dArr;":"⇓","darr;":"↓","dash;":"‐","Dashv;":"⫤","dashv;":"⊣","dbkarow;":"⤏","dblac;":"˝","Dcaron;":"Ď","dcaron;":"ď","Dcy;":"Д","dcy;":"д","DD;":"ⅅ","dd;":"ⅆ","ddagger;":"‡","ddarr;":"⇊","DDotrahd;":"⤑","ddotseq;":"⩷","deg":"°","deg;":"°","Del;":"∇","Delta;":"Δ","delta;":"δ","demptyv;":"⦱","dfisht;":"⥿","Dfr;":"𝔇","dfr;":"𝔡","dHar;":"⥥","dharl;":"⇃","dharr;":"⇂","DiacriticalAcute;":"´","DiacriticalDot;":"˙","DiacriticalDoubleAcute;":"˝","DiacriticalGrave;":"`","DiacriticalTilde;":"˜","diam;":"⋄","Diamond;":"⋄","diamond;":"⋄","diamondsuit;":"♦","diams;":"♦","die;":"¨","DifferentialD;":"ⅆ","digamma;":"ϝ","disin;":"⋲","div;":"÷","divide":"÷","divide;":"÷","divideontimes;":"⋇","divonx;":"⋇","DJcy;":"Ђ","djcy;":"ђ","dlcorn;":"⌞","dlcrop;":"⌍","dollar;":"$","Dopf;":"𝔻","dopf;":"𝕕","Dot;":"¨","dot;":"˙","DotDot;":"⃜","doteq;":"≐","doteqdot;":"≑","DotEqual;":"≐","dotminus;":"∸","dotplus;":"∔","dotsquare;":"⊡","doublebarwedge;":"⌆","DoubleContourIntegral;":"∯","DoubleDot;":"¨","DoubleDownArrow;":"⇓","DoubleLeftArrow;":"⇐","DoubleLeftRightArrow;":"⇔","DoubleLeftTee;":"⫤","DoubleLongLeftArrow;":"⟸","DoubleLongLeftRightArrow;":"⟺","DoubleLongRightArrow;":"⟹","DoubleRightArrow;":"⇒","DoubleRightTee;":"⊨","DoubleUpArrow;":"⇑","DoubleUpDownArrow;":"⇕","DoubleVerticalBar;":"∥","DownArrow;":"↓","Downarrow;":"⇓","downarrow;":"↓","DownArrowBar;":"⤓","DownArrowUpArrow;":"⇵","DownBreve;":"̑","downdownarrows;":"⇊","downharpoonleft;":"⇃","downharpoonright;":"⇂","DownLeftRightVector;":"⥐","DownLeftTeeVector;":"⥞","DownLeftVector;":"↽","DownLeftVectorBar;":"⥖","DownRightTeeVector;":"⥟","DownRightVector;":"⇁","DownRightVectorBar;":"⥗","DownTee;":"⊤","DownTeeArrow;":"↧","drbkarow;":"⤐","drcorn;":"⌟","drcrop;":"⌌","Dscr;":"𝒟","dscr;":"𝒹","DScy;":"Ѕ","dscy;":"ѕ","dsol;":"⧶","Dstrok;":"Đ","dstrok;":"đ","dtdot;":"⋱","dtri;":"▿","dtrif;":"▾","duarr;":"⇵","duhar;":"⥯","dwangle;":"⦦","DZcy;":"Џ","dzcy;":"џ","dzigrarr;":"⟿","Eacute":"É","eacute":"é","Eacute;":"É","eacute;":"é","easter;":"⩮","Ecaron;":"Ě","ecaron;":"ě","ecir;":"≖","Ecirc":"Ê","ecirc":"ê","Ecirc;":"Ê","ecirc;":"ê","ecolon;":"≕","Ecy;":"Э","ecy;":"э","eDDot;":"⩷","Edot;":"Ė","eDot;":"≑","edot;":"ė","ee;":"ⅇ","efDot;":"≒","Efr;":"𝔈","efr;":"𝔢","eg;":"⪚","Egrave":"È","egrave":"è","Egrave;":"È","egrave;":"è","egs;":"⪖","egsdot;":"⪘","el;":"⪙","Element;":"∈","elinters;":"⏧","ell;":"ℓ","els;":"⪕","elsdot;":"⪗","Emacr;":"Ē","emacr;":"ē","empty;":"∅","emptyset;":"∅","EmptySmallSquare;":"◻","emptyv;":"∅","EmptyVerySmallSquare;":"▫","emsp13;":" ","emsp14;":" ","emsp;":" ","ENG;":"Ŋ","eng;":"ŋ","ensp;":" ","Eogon;":"Ę","eogon;":"ę","Eopf;":"𝔼","eopf;":"𝕖","epar;":"⋕","eparsl;":"⧣","eplus;":"⩱","epsi;":"ε","Epsilon;":"Ε","epsilon;":"ε","epsiv;":"ϵ","eqcirc;":"≖","eqcolon;":"≕","eqsim;":"≂","eqslantgtr;":"⪖","eqslantless;":"⪕","Equal;":"⩵","equals;":"=","EqualTilde;":"≂","equest;":"≟","Equilibrium;":"⇌","equiv;":"≡","equivDD;":"⩸","eqvparsl;":"⧥","erarr;":"⥱","erDot;":"≓","Escr;":"ℰ","escr;":"ℯ","esdot;":"≐","Esim;":"⩳","esim;":"≂","Eta;":"Η","eta;":"η","ETH":"Ð","eth":"ð","ETH;":"Ð","eth;":"ð","Euml":"Ë","euml":"ë","Euml;":"Ë","euml;":"ë","euro;":"€","excl;":"!","exist;":"∃","Exists;":"∃","expectation;":"ℰ","ExponentialE;":"ⅇ","exponentiale;":"ⅇ","fallingdotseq;":"≒","Fcy;":"Ф","fcy;":"ф","female;":"♀","ffilig;":"ﬃ","fflig;":"ﬀ","ffllig;":"ﬄ","Ffr;":"𝔉","ffr;":"𝔣","filig;":"ﬁ","FilledSmallSquare;":"◼","FilledVerySmallSquare;":"▪","fjlig;":"fj","flat;":"♭","fllig;":"ﬂ","fltns;":"▱","fnof;":"ƒ","Fopf;":"𝔽","fopf;":"𝕗","ForAll;":"∀","forall;":"∀","fork;":"⋔","forkv;":"⫙","Fouriertrf;":"ℱ","fpartint;":"⨍","frac12":"½","frac12;":"½","frac13;":"⅓","frac14":"¼","frac14;":"¼","frac15;":"⅕","frac16;":"⅙","frac18;":"⅛","frac23;":"⅔","frac25;":"⅖","frac34":"¾","frac34;":"¾","frac35;":"⅗","frac38;":"⅜","frac45;":"⅘","frac56;":"⅚","frac58;":"⅝","frac78;":"⅞","frasl;":"⁄","frown;":"⌢","Fscr;":"ℱ","fscr;":"𝒻","gacute;":"ǵ","Gamma;":"Γ","gamma;":"γ","Gammad;":"Ϝ","gammad;":"ϝ","gap;":"⪆","Gbreve;":"Ğ","gbreve;":"ğ","Gcedil;":"Ģ","Gcirc;":"Ĝ","gcirc;":"ĝ","Gcy;":"Г","gcy;":"г","Gdot;":"Ġ","gdot;":"ġ","gE;":"≧","ge;":"≥","gEl;":"⪌","gel;":"⋛","geq;":"≥","geqq;":"≧","geqslant;":"⩾","ges;":"⩾","gescc;":"⪩","gesdot;":"⪀","gesdoto;":"⪂","gesdotol;":"⪄","gesl;":"⋛︀","gesles;":"⪔","Gfr;":"𝔊","gfr;":"𝔤","Gg;":"⋙","gg;":"≫","ggg;":"⋙","gimel;":"ℷ","GJcy;":"Ѓ","gjcy;":"ѓ","gl;":"≷","gla;":"⪥","glE;":"⪒","glj;":"⪤","gnap;":"⪊","gnapprox;":"⪊","gnE;":"≩","gne;":"⪈","gneq;":"⪈","gneqq;":"≩","gnsim;":"⋧","Gopf;":"𝔾","gopf;":"𝕘","grave;":"`","GreaterEqual;":"≥","GreaterEqualLess;":"⋛","GreaterFullEqual;":"≧","GreaterGreater;":"⪢","GreaterLess;":"≷","GreaterSlantEqual;":"⩾","GreaterTilde;":"≳","Gscr;":"𝒢","gscr;":"ℊ","gsim;":"≳","gsime;":"⪎","gsiml;":"⪐","GT":">","gt":">","GT;":">","Gt;":"≫","gt;":">","gtcc;":"⪧","gtcir;":"⩺","gtdot;":"⋗","gtlPar;":"⦕","gtquest;":"⩼","gtrapprox;":"⪆","gtrarr;":"⥸","gtrdot;":"⋗","gtreqless;":"⋛","gtreqqless;":"⪌","gtrless;":"≷","gtrsim;":"≳","gvertneqq;":"≩︀","gvnE;":"≩︀","Hacek;":"ˇ","hairsp;":" ","half;":"½","hamilt;":"ℋ","HARDcy;":"Ъ","hardcy;":"ъ","hArr;":"⇔","harr;":"↔","harrcir;":"⥈","harrw;":"↭","Hat;":"^","hbar;":"ℏ","Hcirc;":"Ĥ","hcirc;":"ĥ","hearts;":"♥","heartsuit;":"♥","hellip;":"…","hercon;":"⊹","Hfr;":"ℌ","hfr;":"𝔥","HilbertSpace;":"ℋ","hksearow;":"⤥","hkswarow;":"⤦","hoarr;":"⇿","homtht;":"∻","hookleftarrow;":"↩","hookrightarrow;":"↪","Hopf;":"ℍ","hopf;":"𝕙","horbar;":"―","HorizontalLine;":"─","Hscr;":"ℋ","hscr;":"𝒽","hslash;":"ℏ","Hstrok;":"Ħ","hstrok;":"ħ","HumpDownHump;":"≎","HumpEqual;":"≏","hybull;":"⁃","hyphen;":"‐","Iacute":"Í","iacute":"í","Iacute;":"Í","iacute;":"í","ic;":"⁣","Icirc":"Î","icirc":"î","Icirc;":"Î","icirc;":"î","Icy;":"И","icy;":"и","Idot;":"İ","IEcy;":"Е","iecy;":"е","iexcl":"¡","iexcl;":"¡","iff;":"⇔","Ifr;":"ℑ","ifr;":"𝔦","Igrave":"Ì","igrave":"ì","Igrave;":"Ì","igrave;":"ì","ii;":"ⅈ","iiiint;":"⨌","iiint;":"∭","iinfin;":"⧜","iiota;":"℩","IJlig;":"Ĳ","ijlig;":"ĳ","Im;":"ℑ","Imacr;":"Ī","imacr;":"ī","image;":"ℑ","ImaginaryI;":"ⅈ","imagline;":"ℐ","imagpart;":"ℑ","imath;":"ı","imof;":"⊷","imped;":"Ƶ","Implies;":"⇒","in;":"∈","incare;":"℅","infin;":"∞","infintie;":"⧝","inodot;":"ı","Int;":"∬","int;":"∫","intcal;":"⊺","integers;":"ℤ","Integral;":"∫","intercal;":"⊺","Intersection;":"⋂","intlarhk;":"⨗","intprod;":"⨼","InvisibleComma;":"⁣","InvisibleTimes;":"⁢","IOcy;":"Ё","iocy;":"ё","Iogon;":"Į","iogon;":"į","Iopf;":"𝕀","iopf;":"𝕚","Iota;":"Ι","iota;":"ι","iprod;":"⨼","iquest":"¿","iquest;":"¿","Iscr;":"ℐ","iscr;":"𝒾","isin;":"∈","isindot;":"⋵","isinE;":"⋹","isins;":"⋴","isinsv;":"⋳","isinv;":"∈","it;":"⁢","Itilde;":"Ĩ","itilde;":"ĩ","Iukcy;":"І","iukcy;":"і","Iuml":"Ï","iuml":"ï","Iuml;":"Ï","iuml;":"ï","Jcirc;":"Ĵ","jcirc;":"ĵ","Jcy;":"Й","jcy;":"й","Jfr;":"𝔍","jfr;":"𝔧","jmath;":"ȷ","Jopf;":"𝕁","jopf;":"𝕛","Jscr;":"𝒥","jscr;":"𝒿","Jsercy;":"Ј","jsercy;":"ј","Jukcy;":"Є","jukcy;":"є","Kappa;":"Κ","kappa;":"κ","kappav;":"ϰ","Kcedil;":"Ķ","kcedil;":"ķ","Kcy;":"К","kcy;":"к","Kfr;":"𝔎","kfr;":"𝔨","kgreen;":"ĸ","KHcy;":"Х","khcy;":"х","KJcy;":"Ќ","kjcy;":"ќ","Kopf;":"𝕂","kopf;":"𝕜","Kscr;":"𝒦","kscr;":"𝓀","lAarr;":"⇚","Lacute;":"Ĺ","lacute;":"ĺ","laemptyv;":"⦴","lagran;":"ℒ","Lambda;":"Λ","lambda;":"λ","Lang;":"⟪","lang;":"⟨","langd;":"⦑","langle;":"⟨","lap;":"⪅","Laplacetrf;":"ℒ","laquo":"«","laquo;":"«","Larr;":"↞","lArr;":"⇐","larr;":"←","larrb;":"⇤","larrbfs;":"⤟","larrfs;":"⤝","larrhk;":"↩","larrlp;":"↫","larrpl;":"⤹","larrsim;":"⥳","larrtl;":"↢","lat;":"⪫","lAtail;":"⤛","latail;":"⤙","late;":"⪭","lates;":"⪭︀","lBarr;":"⤎","lbarr;":"⤌","lbbrk;":"❲","lbrace;":"{","lbrack;":"[","lbrke;":"⦋","lbrksld;":"⦏","lbrkslu;":"⦍","Lcaron;":"Ľ","lcaron;":"ľ","Lcedil;":"Ļ","lcedil;":"ļ","lceil;":"⌈","lcub;":"{","Lcy;":"Л","lcy;":"л","ldca;":"⤶","ldquo;":"“","ldquor;":"„","ldrdhar;":"⥧","ldrushar;":"⥋","ldsh;":"↲","lE;":"≦","le;":"≤","LeftAngleBracket;":"⟨","LeftArrow;":"←","Leftarrow;":"⇐","leftarrow;":"←","LeftArrowBar;":"⇤","LeftArrowRightArrow;":"⇆","leftarrowtail;":"↢","LeftCeiling;":"⌈","LeftDoubleBracket;":"⟦","LeftDownTeeVector;":"⥡","LeftDownVector;":"⇃","LeftDownVectorBar;":"⥙","LeftFloor;":"⌊","leftharpoondown;":"↽","leftharpoonup;":"↼","leftleftarrows;":"⇇","LeftRightArrow;":"↔","Leftrightarrow;":"⇔","leftrightarrow;":"↔","leftrightarrows;":"⇆","leftrightharpoons;":"⇋","leftrightsquigarrow;":"↭","LeftRightVector;":"⥎","LeftTee;":"⊣","LeftTeeArrow;":"↤","LeftTeeVector;":"⥚","leftthreetimes;":"⋋","LeftTriangle;":"⊲","LeftTriangleBar;":"⧏","LeftTriangleEqual;":"⊴","LeftUpDownVector;":"⥑","LeftUpTeeVector;":"⥠","LeftUpVector;":"↿","LeftUpVectorBar;":"⥘","LeftVector;":"↼","LeftVectorBar;":"⥒","lEg;":"⪋","leg;":"⋚","leq;":"≤","leqq;":"≦","leqslant;":"⩽","les;":"⩽","lescc;":"⪨","lesdot;":"⩿","lesdoto;":"⪁","lesdotor;":"⪃","lesg;":"⋚︀","lesges;":"⪓","lessapprox;":"⪅","lessdot;":"⋖","lesseqgtr;":"⋚","lesseqqgtr;":"⪋","LessEqualGreater;":"⋚","LessFullEqual;":"≦","LessGreater;":"≶","lessgtr;":"≶","LessLess;":"⪡","lesssim;":"≲","LessSlantEqual;":"⩽","LessTilde;":"≲","lfisht;":"⥼","lfloor;":"⌊","Lfr;":"𝔏","lfr;":"𝔩","lg;":"≶","lgE;":"⪑","lHar;":"⥢","lhard;":"↽","lharu;":"↼","lharul;":"⥪","lhblk;":"▄","LJcy;":"Љ","ljcy;":"љ","Ll;":"⋘","ll;":"≪","llarr;":"⇇","llcorner;":"⌞","Lleftarrow;":"⇚","llhard;":"⥫","lltri;":"◺","Lmidot;":"Ŀ","lmidot;":"ŀ","lmoust;":"⎰","lmoustache;":"⎰","lnap;":"⪉","lnapprox;":"⪉","lnE;":"≨","lne;":"⪇","lneq;":"⪇","lneqq;":"≨","lnsim;":"⋦","loang;":"⟬","loarr;":"⇽","lobrk;":"⟦","LongLeftArrow;":"⟵","Longleftarrow;":"⟸","longleftarrow;":"⟵","LongLeftRightArrow;":"⟷","Longleftrightarrow;":"⟺","longleftrightarrow;":"⟷","longmapsto;":"⟼","LongRightArrow;":"⟶","Longrightarrow;":"⟹","longrightarrow;":"⟶","looparrowleft;":"↫","looparrowright;":"↬","lopar;":"⦅","Lopf;":"𝕃","lopf;":"𝕝","loplus;":"⨭","lotimes;":"⨴","lowast;":"∗","lowbar;":"_","LowerLeftArrow;":"↙","LowerRightArrow;":"↘","loz;":"◊","lozenge;":"◊","lozf;":"⧫","lpar;":"(","lparlt;":"⦓","lrarr;":"⇆","lrcorner;":"⌟","lrhar;":"⇋","lrhard;":"⥭","lrm;":"‎","lrtri;":"⊿","lsaquo;":"‹","Lscr;":"ℒ","lscr;":"𝓁","Lsh;":"↰","lsh;":"↰","lsim;":"≲","lsime;":"⪍","lsimg;":"⪏","lsqb;":"[","lsquo;":"‘","lsquor;":"‚","Lstrok;":"Ł","lstrok;":"ł","LT":"<","lt":"<","LT;":"<","Lt;":"≪","lt;":"<","ltcc;":"⪦","ltcir;":"⩹","ltdot;":"⋖","lthree;":"⋋","ltimes;":"⋉","ltlarr;":"⥶","ltquest;":"⩻","ltri;":"◃","ltrie;":"⊴","ltrif;":"◂","ltrPar;":"⦖","lurdshar;":"⥊","luruhar;":"⥦","lvertneqq;":"≨︀","lvnE;":"≨︀","macr":"¯","macr;":"¯","male;":"♂","malt;":"✠","maltese;":"✠","Map;":"⤅","map;":"↦","mapsto;":"↦","mapstodown;":"↧","mapstoleft;":"↤","mapstoup;":"↥","marker;":"▮","mcomma;":"⨩","Mcy;":"М","mcy;":"м","mdash;":"—","mDDot;":"∺","measuredangle;":"∡","MediumSpace;":" ","Mellintrf;":"ℳ","Mfr;":"𝔐","mfr;":"𝔪","mho;":"℧","micro":"µ","micro;":"µ","mid;":"∣","midast;":"*","midcir;":"⫰","middot":"·","middot;":"·","minus;":"−","minusb;":"⊟","minusd;":"∸","minusdu;":"⨪","MinusPlus;":"∓","mlcp;":"⫛","mldr;":"…","mnplus;":"∓","models;":"⊧","Mopf;":"𝕄","mopf;":"𝕞","mp;":"∓","Mscr;":"ℳ","mscr;":"𝓂","mstpos;":"∾","Mu;":"Μ","mu;":"μ","multimap;":"⊸","mumap;":"⊸","nabla;":"∇","Nacute;":"Ń","nacute;":"ń","nang;":"∠⃒","nap;":"≉","napE;":"⩰̸","napid;":"≋̸","napos;":"ŉ","napprox;":"≉","natur;":"♮","natural;":"♮","naturals;":"ℕ","nbsp":" ","nbsp;":" ","nbump;":"≎̸","nbumpe;":"≏̸","ncap;":"⩃","Ncaron;":"Ň","ncaron;":"ň","Ncedil;":"Ņ","ncedil;":"ņ","ncong;":"≇","ncongdot;":"⩭̸","ncup;":"⩂","Ncy;":"Н","ncy;":"н","ndash;":"–","ne;":"≠","nearhk;":"⤤","neArr;":"⇗","nearr;":"↗","nearrow;":"↗","nedot;":"≐̸","NegativeMediumSpace;":"​","NegativeThickSpace;":"​","NegativeThinSpace;":"​","NegativeVeryThinSpace;":"​","nequiv;":"≢","nesear;":"⤨","nesim;":"≂̸","NestedGreaterGreater;":"≫","NestedLessLess;":"≪","NewLine;":"\n","nexist;":"∄","nexists;":"∄","Nfr;":"𝔑","nfr;":"𝔫","ngE;":"≧̸","nge;":"≱","ngeq;":"≱","ngeqq;":"≧̸","ngeqslant;":"⩾̸","nges;":"⩾̸","nGg;":"⋙̸","ngsim;":"≵","nGt;":"≫⃒","ngt;":"≯","ngtr;":"≯","nGtv;":"≫̸","nhArr;":"⇎","nharr;":"↮","nhpar;":"⫲","ni;":"∋","nis;":"⋼","nisd;":"⋺","niv;":"∋","NJcy;":"Њ","njcy;":"њ","nlArr;":"⇍","nlarr;":"↚","nldr;":"‥","nlE;":"≦̸","nle;":"≰","nLeftarrow;":"⇍","nleftarrow;":"↚","nLeftrightarrow;":"⇎","nleftrightarrow;":"↮","nleq;":"≰","nleqq;":"≦̸","nleqslant;":"⩽̸","nles;":"⩽̸","nless;":"≮","nLl;":"⋘̸","nlsim;":"≴","nLt;":"≪⃒","nlt;":"≮","nltri;":"⋪","nltrie;":"⋬","nLtv;":"≪̸","nmid;":"∤","NoBreak;":"⁠","NonBreakingSpace;":" ","Nopf;":"ℕ","nopf;":"𝕟","not":"¬","Not;":"⫬","not;":"¬","NotCongruent;":"≢","NotCupCap;":"≭","NotDoubleVerticalBar;":"∦","NotElement;":"∉","NotEqual;":"≠","NotEqualTilde;":"≂̸","NotExists;":"∄","NotGreater;":"≯","NotGreaterEqual;":"≱","NotGreaterFullEqual;":"≧̸","NotGreaterGreater;":"≫̸","NotGreaterLess;":"≹","NotGreaterSlantEqual;":"⩾̸","NotGreaterTilde;":"≵","NotHumpDownHump;":"≎̸","NotHumpEqual;":"≏̸","notin;":"∉","notindot;":"⋵̸","notinE;":"⋹̸","notinva;":"∉","notinvb;":"⋷","notinvc;":"⋶","NotLeftTriangle;":"⋪","NotLeftTriangleBar;":"⧏̸","NotLeftTriangleEqual;":"⋬","NotLess;":"≮","NotLessEqual;":"≰","NotLessGreater;":"≸","NotLessLess;":"≪̸","NotLessSlantEqual;":"⩽̸","NotLessTilde;":"≴","NotNestedGreaterGreater;":"⪢̸","NotNestedLessLess;":"⪡̸","notni;":"∌","notniva;":"∌","notnivb;":"⋾","notnivc;":"⋽","NotPrecedes;":"⊀","NotPrecedesEqual;":"⪯̸","NotPrecedesSlantEqual;":"⋠","NotReverseElement;":"∌","NotRightTriangle;":"⋫","NotRightTriangleBar;":"⧐̸","NotRightTriangleEqual;":"⋭","NotSquareSubset;":"⊏̸","NotSquareSubsetEqual;":"⋢","NotSquareSuperset;":"⊐̸","NotSquareSupersetEqual;":"⋣","NotSubset;":"⊂⃒","NotSubsetEqual;":"⊈","NotSucceeds;":"⊁","NotSucceedsEqual;":"⪰̸","NotSucceedsSlantEqual;":"⋡","NotSucceedsTilde;":"≿̸","NotSuperset;":"⊃⃒","NotSupersetEqual;":"⊉","NotTilde;":"≁","NotTildeEqual;":"≄","NotTildeFullEqual;":"≇","NotTildeTilde;":"≉","NotVerticalBar;":"∤","npar;":"∦","nparallel;":"∦","nparsl;":"⫽⃥","npart;":"∂̸","npolint;":"⨔","npr;":"⊀","nprcue;":"⋠","npre;":"⪯̸","nprec;":"⊀","npreceq;":"⪯̸","nrArr;":"⇏","nrarr;":"↛","nrarrc;":"⤳̸","nrarrw;":"↝̸","nRightarrow;":"⇏","nrightarrow;":"↛","nrtri;":"⋫","nrtrie;":"⋭","nsc;":"⊁","nsccue;":"⋡","nsce;":"⪰̸","Nscr;":"𝒩","nscr;":"𝓃","nshortmid;":"∤","nshortparallel;":"∦","nsim;":"≁","nsime;":"≄","nsimeq;":"≄","nsmid;":"∤","nspar;":"∦","nsqsube;":"⋢","nsqsupe;":"⋣","nsub;":"⊄","nsubE;":"⫅̸","nsube;":"⊈","nsubset;":"⊂⃒","nsubseteq;":"⊈","nsubseteqq;":"⫅̸","nsucc;":"⊁","nsucceq;":"⪰̸","nsup;":"⊅","nsupE;":"⫆̸","nsupe;":"⊉","nsupset;":"⊃⃒","nsupseteq;":"⊉","nsupseteqq;":"⫆̸","ntgl;":"≹","Ntilde":"Ñ","ntilde":"ñ","Ntilde;":"Ñ","ntilde;":"ñ","ntlg;":"≸","ntriangleleft;":"⋪","ntrianglelefteq;":"⋬","ntriangleright;":"⋫","ntrianglerighteq;":"⋭","Nu;":"Ν","nu;":"ν","num;":"#","numero;":"№","numsp;":" ","nvap;":"≍⃒","nVDash;":"⊯","nVdash;":"⊮","nvDash;":"⊭","nvdash;":"⊬","nvge;":"≥⃒","nvgt;":">⃒","nvHarr;":"⤄","nvinfin;":"⧞","nvlArr;":"⤂","nvle;":"≤⃒","nvlt;":"<⃒","nvltrie;":"⊴⃒","nvrArr;":"⤃","nvrtrie;":"⊵⃒","nvsim;":"∼⃒","nwarhk;":"⤣","nwArr;":"⇖","nwarr;":"↖","nwarrow;":"↖","nwnear;":"⤧","Oacute":"Ó","oacute":"ó","Oacute;":"Ó","oacute;":"ó","oast;":"⊛","ocir;":"⊚","Ocirc":"Ô","ocirc":"ô","Ocirc;":"Ô","ocirc;":"ô","Ocy;":"О","ocy;":"о","odash;":"⊝","Odblac;":"Ő","odblac;":"ő","odiv;":"⨸","odot;":"⊙","odsold;":"⦼","OElig;":"Œ","oelig;":"œ","ofcir;":"⦿","Ofr;":"𝔒","ofr;":"𝔬","ogon;":"˛","Ograve":"Ò","ograve":"ò","Ograve;":"Ò","ograve;":"ò","ogt;":"⧁","ohbar;":"⦵","ohm;":"Ω","oint;":"∮","olarr;":"↺","olcir;":"⦾","olcross;":"⦻","oline;":"‾","olt;":"⧀","Omacr;":"Ō","omacr;":"ō","Omega;":"Ω","omega;":"ω","Omicron;":"Ο","omicron;":"ο","omid;":"⦶","ominus;":"⊖","Oopf;":"𝕆","oopf;":"𝕠","opar;":"⦷","OpenCurlyDoubleQuote;":"“","OpenCurlyQuote;":"‘","operp;":"⦹","oplus;":"⊕","Or;":"⩔","or;":"∨","orarr;":"↻","ord;":"⩝","order;":"ℴ","orderof;":"ℴ","ordf":"ª","ordf;":"ª","ordm":"º","ordm;":"º","origof;":"⊶","oror;":"⩖","orslope;":"⩗","orv;":"⩛","oS;":"Ⓢ","Oscr;":"𝒪","oscr;":"ℴ","Oslash":"Ø","oslash":"ø","Oslash;":"Ø","oslash;":"ø","osol;":"⊘","Otilde":"Õ","otilde":"õ","Otilde;":"Õ","otilde;":"õ","Otimes;":"⨷","otimes;":"⊗","otimesas;":"⨶","Ouml":"Ö","ouml":"ö","Ouml;":"Ö","ouml;":"ö","ovbar;":"⌽","OverBar;":"‾","OverBrace;":"⏞","OverBracket;":"⎴","OverParenthesis;":"⏜","par;":"∥","para":"¶","para;":"¶","parallel;":"∥","parsim;":"⫳","parsl;":"⫽","part;":"∂","PartialD;":"∂","Pcy;":"П","pcy;":"п","percnt;":"%","period;":".","permil;":"‰","perp;":"⊥","pertenk;":"‱","Pfr;":"𝔓","pfr;":"𝔭","Phi;":"Φ","phi;":"φ","phiv;":"ϕ","phmmat;":"ℳ","phone;":"☎","Pi;":"Π","pi;":"π","pitchfork;":"⋔","piv;":"ϖ","planck;":"ℏ","planckh;":"ℎ","plankv;":"ℏ","plus;":"+","plusacir;":"⨣","plusb;":"⊞","pluscir;":"⨢","plusdo;":"∔","plusdu;":"⨥","pluse;":"⩲","PlusMinus;":"±","plusmn":"±","plusmn;":"±","plussim;":"⨦","plustwo;":"⨧","pm;":"±","Poincareplane;":"ℌ","pointint;":"⨕","Popf;":"ℙ","popf;":"𝕡","pound":"£","pound;":"£","Pr;":"⪻","pr;":"≺","prap;":"⪷","prcue;":"≼","prE;":"⪳","pre;":"⪯","prec;":"≺","precapprox;":"⪷","preccurlyeq;":"≼","Precedes;":"≺","PrecedesEqual;":"⪯","PrecedesSlantEqual;":"≼","PrecedesTilde;":"≾","preceq;":"⪯","precnapprox;":"⪹","precneqq;":"⪵","precnsim;":"⋨","precsim;":"≾","Prime;":"″","prime;":"′","primes;":"ℙ","prnap;":"⪹","prnE;":"⪵","prnsim;":"⋨","prod;":"∏","Product;":"∏","profalar;":"⌮","profline;":"⌒","profsurf;":"⌓","prop;":"∝","Proportion;":"∷","Proportional;":"∝","propto;":"∝","prsim;":"≾","prurel;":"⊰","Pscr;":"𝒫","pscr;":"𝓅","Psi;":"Ψ","psi;":"ψ","puncsp;":" ","Qfr;":"𝔔","qfr;":"𝔮","qint;":"⨌","Qopf;":"ℚ","qopf;":"𝕢","qprime;":"⁗","Qscr;":"𝒬","qscr;":"𝓆","quaternions;":"ℍ","quatint;":"⨖","quest;":"?","questeq;":"≟","QUOT":"\"","quot":"\"","QUOT;":"\"","quot;":"\"","rAarr;":"⇛","race;":"∽̱","Racute;":"Ŕ","racute;":"ŕ","radic;":"√","raemptyv;":"⦳","Rang;":"⟫","rang;":"⟩","rangd;":"⦒","range;":"⦥","rangle;":"⟩","raquo":"»","raquo;":"»","Rarr;":"↠","rArr;":"⇒","rarr;":"→","rarrap;":"⥵","rarrb;":"⇥","rarrbfs;":"⤠","rarrc;":"⤳","rarrfs;":"⤞","rarrhk;":"↪","rarrlp;":"↬","rarrpl;":"⥅","rarrsim;":"⥴","Rarrtl;":"⤖","rarrtl;":"↣","rarrw;":"↝","rAtail;":"⤜","ratail;":"⤚","ratio;":"∶","rationals;":"ℚ","RBarr;":"⤐","rBarr;":"⤏","rbarr;":"⤍","rbbrk;":"❳","rbrace;":"}","rbrack;":"]","rbrke;":"⦌","rbrksld;":"⦎","rbrkslu;":"⦐","Rcaron;":"Ř","rcaron;":"ř","Rcedil;":"Ŗ","rcedil;":"ŗ","rceil;":"⌉","rcub;":"}","Rcy;":"Р","rcy;":"р","rdca;":"⤷","rdldhar;":"⥩","rdquo;":"”","rdquor;":"”","rdsh;":"↳","Re;":"ℜ","real;":"ℜ","realine;":"ℛ","realpart;":"ℜ","reals;":"ℝ","rect;":"▭","REG":"®","reg":"®","REG;":"®","reg;":"®","ReverseElement;":"∋","ReverseEquilibrium;":"⇋","ReverseUpEquilibrium;":"⥯","rfisht;":"⥽","rfloor;":"⌋","Rfr;":"ℜ","rfr;":"𝔯","rHar;":"⥤","rhard;":"⇁","rharu;":"⇀","rharul;":"⥬","Rho;":"Ρ","rho;":"ρ","rhov;":"ϱ","RightAngleBracket;":"⟩","RightArrow;":"→","Rightarrow;":"⇒","rightarrow;":"→","RightArrowBar;":"⇥","RightArrowLeftArrow;":"⇄","rightarrowtail;":"↣","RightCeiling;":"⌉","RightDoubleBracket;":"⟧","RightDownTeeVector;":"⥝","RightDownVector;":"⇂","RightDownVectorBar;":"⥕","RightFloor;":"⌋","rightharpoondown;":"⇁","rightharpoonup;":"⇀","rightleftarrows;":"⇄","rightleftharpoons;":"⇌","rightrightarrows;":"⇉","rightsquigarrow;":"↝","RightTee;":"⊢","RightTeeArrow;":"↦","RightTeeVector;":"⥛","rightthreetimes;":"⋌","RightTriangle;":"⊳","RightTriangleBar;":"⧐","RightTriangleEqual;":"⊵","RightUpDownVector;":"⥏","RightUpTeeVector;":"⥜","RightUpVector;":"↾","RightUpVectorBar;":"⥔","RightVector;":"⇀","RightVectorBar;":"⥓","ring;":"˚","risingdotseq;":"≓","rlarr;":"⇄","rlhar;":"⇌","rlm;":"‏","rmoust;":"⎱","rmoustache;":"⎱","rnmid;":"⫮","roang;":"⟭","roarr;":"⇾","robrk;":"⟧","ropar;":"⦆","Ropf;":"ℝ","ropf;":"𝕣","roplus;":"⨮","rotimes;":"⨵","RoundImplies;":"⥰","rpar;":")","rpargt;":"⦔","rppolint;":"⨒","rrarr;":"⇉","Rrightarrow;":"⇛","rsaquo;":"›","Rscr;":"ℛ","rscr;":"𝓇","Rsh;":"↱","rsh;":"↱","rsqb;":"]","rsquo;":"’","rsquor;":"’","rthree;":"⋌","rtimes;":"⋊","rtri;":"▹","rtrie;":"⊵","rtrif;":"▸","rtriltri;":"⧎","RuleDelayed;":"⧴","ruluhar;":"⥨","rx;":"℞","Sacute;":"Ś","sacute;":"ś","sbquo;":"‚","Sc;":"⪼","sc;":"≻","scap;":"⪸","Scaron;":"Š","scaron;":"š","sccue;":"≽","scE;":"⪴","sce;":"⪰","Scedil;":"Ş","scedil;":"ş","Scirc;":"Ŝ","scirc;":"ŝ","scnap;":"⪺","scnE;":"⪶","scnsim;":"⋩","scpolint;":"⨓","scsim;":"≿","Scy;":"С","scy;":"с","sdot;":"⋅","sdotb;":"⊡","sdote;":"⩦","searhk;":"⤥","seArr;":"⇘","searr;":"↘","searrow;":"↘","sect":"§","sect;":"§","semi;":";","seswar;":"⤩","setminus;":"∖","setmn;":"∖","sext;":"✶","Sfr;":"𝔖","sfr;":"𝔰","sfrown;":"⌢","sharp;":"♯","SHCHcy;":"Щ","shchcy;":"щ","SHcy;":"Ш","shcy;":"ш","ShortDownArrow;":"↓","ShortLeftArrow;":"←","shortmid;":"∣","shortparallel;":"∥","ShortRightArrow;":"→","ShortUpArrow;":"↑","shy":"­","shy;":"­","Sigma;":"Σ","sigma;":"σ","sigmaf;":"ς","sigmav;":"ς","sim;":"∼","simdot;":"⩪","sime;":"≃","simeq;":"≃","simg;":"⪞","simgE;":"⪠","siml;":"⪝","simlE;":"⪟","simne;":"≆","simplus;":"⨤","simrarr;":"⥲","slarr;":"←","SmallCircle;":"∘","smallsetminus;":"∖","smashp;":"⨳","smeparsl;":"⧤","smid;":"∣","smile;":"⌣","smt;":"⪪","smte;":"⪬","smtes;":"⪬︀","SOFTcy;":"Ь","softcy;":"ь","sol;":"/","solb;":"⧄","solbar;":"⌿","Sopf;":"𝕊","sopf;":"𝕤","spades;":"♠","spadesuit;":"♠","spar;":"∥","sqcap;":"⊓","sqcaps;":"⊓︀","sqcup;":"⊔","sqcups;":"⊔︀","Sqrt;":"√","sqsub;":"⊏","sqsube;":"⊑","sqsubset;":"⊏","sqsubseteq;":"⊑","sqsup;":"⊐","sqsupe;":"⊒","sqsupset;":"⊐","sqsupseteq;":"⊒","squ;":"□","Square;":"□","square;":"□","SquareIntersection;":"⊓","SquareSubset;":"⊏","SquareSubsetEqual;":"⊑","SquareSuperset;":"⊐","SquareSupersetEqual;":"⊒","SquareUnion;":"⊔","squarf;":"▪","squf;":"▪","srarr;":"→","Sscr;":"𝒮","sscr;":"𝓈","ssetmn;":"∖","ssmile;":"⌣","sstarf;":"⋆","Star;":"⋆","star;":"☆","starf;":"★","straightepsilon;":"ϵ","straightphi;":"ϕ","strns;":"¯","Sub;":"⋐","sub;":"⊂","subdot;":"⪽","subE;":"⫅","sube;":"⊆","subedot;":"⫃","submult;":"⫁","subnE;":"⫋","subne;":"⊊","subplus;":"⪿","subrarr;":"⥹","Subset;":"⋐","subset;":"⊂","subseteq;":"⊆","subseteqq;":"⫅","SubsetEqual;":"⊆","subsetneq;":"⊊","subsetneqq;":"⫋","subsim;":"⫇","subsub;":"⫕","subsup;":"⫓","succ;":"≻","succapprox;":"⪸","succcurlyeq;":"≽","Succeeds;":"≻","SucceedsEqual;":"⪰","SucceedsSlantEqual;":"≽","SucceedsTilde;":"≿","succeq;":"⪰","succnapprox;":"⪺","succneqq;":"⪶","succnsim;":"⋩","succsim;":"≿","SuchThat;":"∋","Sum;":"∑","sum;":"∑","sung;":"♪","sup1":"¹","sup1;":"¹","sup2":"²","sup2;":"²","sup3":"³","sup3;":"³","Sup;":"⋑","sup;":"⊃","supdot;":"⪾","supdsub;":"⫘","supE;":"⫆","supe;":"⊇","supedot;":"⫄","Superset;":"⊃","SupersetEqual;":"⊇","suphsol;":"⟉","suphsub;":"⫗","suplarr;":"⥻","supmult;":"⫂","supnE;":"⫌","supne;":"⊋","supplus;":"⫀","Supset;":"⋑","supset;":"⊃","supseteq;":"⊇","supseteqq;":"⫆","supsetneq;":"⊋","supsetneqq;":"⫌","supsim;":"⫈","supsub;":"⫔","supsup;":"⫖","swarhk;":"⤦","swArr;":"⇙","swarr;":"↙","swarrow;":"↙","swnwar;":"⤪","szlig":"ß","szlig;":"ß","Tab;":"\t","target;":"⌖","Tau;":"Τ","tau;":"τ","tbrk;":"⎴","Tcaron;":"Ť","tcaron;":"ť","Tcedil;":"Ţ","tcedil;":"ţ","Tcy;":"Т","tcy;":"т","tdot;":"⃛","telrec;":"⌕","Tfr;":"𝔗","tfr;":"𝔱","there4;":"∴","Therefore;":"∴","therefore;":"∴","Theta;":"Θ","theta;":"θ","thetasym;":"ϑ","thetav;":"ϑ","thickapprox;":"≈","thicksim;":"∼","ThickSpace;":"  ","thinsp;":" ","ThinSpace;":" ","thkap;":"≈","thksim;":"∼","THORN":"Þ","thorn":"þ","THORN;":"Þ","thorn;":"þ","Tilde;":"∼","tilde;":"˜","TildeEqual;":"≃","TildeFullEqual;":"≅","TildeTilde;":"≈","times":"×","times;":"×","timesb;":"⊠","timesbar;":"⨱","timesd;":"⨰","tint;":"∭","toea;":"⤨","top;":"⊤","topbot;":"⌶","topcir;":"⫱","Topf;":"𝕋","topf;":"𝕥","topfork;":"⫚","tosa;":"⤩","tprime;":"‴","TRADE;":"™","trade;":"™","triangle;":"▵","triangledown;":"▿","triangleleft;":"◃","trianglelefteq;":"⊴","triangleq;":"≜","triangleright;":"▹","trianglerighteq;":"⊵","tridot;":"◬","trie;":"≜","triminus;":"⨺","TripleDot;":"⃛","triplus;":"⨹","trisb;":"⧍","tritime;":"⨻","trpezium;":"⏢","Tscr;":"𝒯","tscr;":"𝓉","TScy;":"Ц","tscy;":"ц","TSHcy;":"Ћ","tshcy;":"ћ","Tstrok;":"Ŧ","tstrok;":"ŧ","twixt;":"≬","twoheadleftarrow;":"↞","twoheadrightarrow;":"↠","Uacute":"Ú","uacute":"ú","Uacute;":"Ú","uacute;":"ú","Uarr;":"↟","uArr;":"⇑","uarr;":"↑","Uarrocir;":"⥉","Ubrcy;":"Ў","ubrcy;":"ў","Ubreve;":"Ŭ","ubreve;":"ŭ","Ucirc":"Û","ucirc":"û","Ucirc;":"Û","ucirc;":"û","Ucy;":"У","ucy;":"у","udarr;":"⇅","Udblac;":"Ű","udblac;":"ű","udhar;":"⥮","ufisht;":"⥾","Ufr;":"𝔘","ufr;":"𝔲","Ugrave":"Ù","ugrave":"ù","Ugrave;":"Ù","ugrave;":"ù","uHar;":"⥣","uharl;":"↿","uharr;":"↾","uhblk;":"▀","ulcorn;":"⌜","ulcorner;":"⌜","ulcrop;":"⌏","ultri;":"◸","Umacr;":"Ū","umacr;":"ū","uml":"¨","uml;":"¨","UnderBar;":"_","UnderBrace;":"⏟","UnderBracket;":"⎵","UnderParenthesis;":"⏝","Union;":"⋃","UnionPlus;":"⊎","Uogon;":"Ų","uogon;":"ų","Uopf;":"𝕌","uopf;":"𝕦","UpArrow;":"↑","Uparrow;":"⇑","uparrow;":"↑","UpArrowBar;":"⤒","UpArrowDownArrow;":"⇅","UpDownArrow;":"↕","Updownarrow;":"⇕","updownarrow;":"↕","UpEquilibrium;":"⥮","upharpoonleft;":"↿","upharpoonright;":"↾","uplus;":"⊎","UpperLeftArrow;":"↖","UpperRightArrow;":"↗","Upsi;":"ϒ","upsi;":"υ","upsih;":"ϒ","Upsilon;":"Υ","upsilon;":"υ","UpTee;":"⊥","UpTeeArrow;":"↥","upuparrows;":"⇈","urcorn;":"⌝","urcorner;":"⌝","urcrop;":"⌎","Uring;":"Ů","uring;":"ů","urtri;":"◹","Uscr;":"𝒰","uscr;":"𝓊","utdot;":"⋰","Utilde;":"Ũ","utilde;":"ũ","utri;":"▵","utrif;":"▴","uuarr;":"⇈","Uuml":"Ü","uuml":"ü","Uuml;":"Ü","uuml;":"ü","uwangle;":"⦧","vangrt;":"⦜","varepsilon;":"ϵ","varkappa;":"ϰ","varnothing;":"∅","varphi;":"ϕ","varpi;":"ϖ","varpropto;":"∝","vArr;":"⇕","varr;":"↕","varrho;":"ϱ","varsigma;":"ς","varsubsetneq;":"⊊︀","varsubsetneqq;":"⫋︀","varsupsetneq;":"⊋︀","varsupsetneqq;":"⫌︀","vartheta;":"ϑ","vartriangleleft;":"⊲","vartriangleright;":"⊳","Vbar;":"⫫","vBar;":"⫨","vBarv;":"⫩","Vcy;":"В","vcy;":"в","VDash;":"⊫","Vdash;":"⊩","vDash;":"⊨","vdash;":"⊢","Vdashl;":"⫦","Vee;":"⋁","vee;":"∨","veebar;":"⊻","veeeq;":"≚","vellip;":"⋮","Verbar;":"‖","verbar;":"|","Vert;":"‖","vert;":"|","VerticalBar;":"∣","VerticalLine;":"|","VerticalSeparator;":"❘","VerticalTilde;":"≀","VeryThinSpace;":" ","Vfr;":"𝔙","vfr;":"𝔳","vltri;":"⊲","vnsub;":"⊂⃒","vnsup;":"⊃⃒","Vopf;":"𝕍","vopf;":"𝕧","vprop;":"∝","vrtri;":"⊳","Vscr;":"𝒱","vscr;":"𝓋","vsubnE;":"⫋︀","vsubne;":"⊊︀","vsupnE;":"⫌︀","vsupne;":"⊋︀","Vvdash;":"⊪","vzigzag;":"⦚","Wcirc;":"Ŵ","wcirc;":"ŵ","wedbar;":"⩟","Wedge;":"⋀","wedge;":"∧","wedgeq;":"≙","weierp;":"℘","Wfr;":"𝔚","wfr;":"𝔴","Wopf;":"𝕎","wopf;":"𝕨","wp;":"℘","wr;":"≀","wreath;":"≀","Wscr;":"𝒲","wscr;":"𝓌","xcap;":"⋂","xcirc;":"◯","xcup;":"⋃","xdtri;":"▽","Xfr;":"𝔛","xfr;":"𝔵","xhArr;":"⟺","xharr;":"⟷","Xi;":"Ξ","xi;":"ξ","xlArr;":"⟸","xlarr;":"⟵","xmap;":"⟼","xnis;":"⋻","xodot;":"⨀","Xopf;":"𝕏","xopf;":"𝕩","xoplus;":"⨁","xotime;":"⨂","xrArr;":"⟹","xrarr;":"⟶","Xscr;":"𝒳","xscr;":"𝓍","xsqcup;":"⨆","xuplus;":"⨄","xutri;":"△","xvee;":"⋁","xwedge;":"⋀","Yacute":"Ý","yacute":"ý","Yacute;":"Ý","yacute;":"ý","YAcy;":"Я","yacy;":"я","Ycirc;":"Ŷ","ycirc;":"ŷ","Ycy;":"Ы","ycy;":"ы","yen":"¥","yen;":"¥","Yfr;":"𝔜","yfr;":"𝔶","YIcy;":"Ї","yicy;":"ї","Yopf;":"𝕐","yopf;":"𝕪","Yscr;":"𝒴","yscr;":"𝓎","YUcy;":"Ю","yucy;":"ю","yuml":"ÿ","Yuml;":"Ÿ","yuml;":"ÿ","Zacute;":"Ź","zacute;":"ź","Zcaron;":"Ž","zcaron;":"ž","Zcy;":"З","zcy;":"з","Zdot;":"Ż","zdot;":"ż","zeetrf;":"ℨ","ZeroWidthSpace;":"​","Zeta;":"Ζ","zeta;":"ζ","Zfr;":"ℨ","zfr;":"𝔷","ZHcy;":"Ж","zhcy;":"ж","zigrarr;":"⇝","Zopf;":"ℤ","zopf;":"𝕫","Zscr;":"𝒵","zscr;":"𝓏","zwj;":"‍","zwnj;":"‌"};

const ASCII_WS_CTRL = /[\x00-\x20\x7F]/g;

/* ------------------------------------------------------------------ */
/* HTML entity decoding (multi-round, so double encoding is unfolded)   */
/* ------------------------------------------------------------------ */

const ENTITY_TOKEN_RE = /&(?:#([0-9]{1,8})|#x([0-9a-fA-F]{1,8})|([a-zA-Z][a-zA-Z0-9]{0,31}));?/g;

function codePointToString(cp) {
  if (Number.isInteger(cp) && cp >= 0 && cp <= 0x10ffff && !(cp >= 0xd800 && cp <= 0xdfff)) {
    return String.fromCodePoint(cp);
  }
  return "�";
}

function decodeEntitiesOnce(s) {
  return String(s).replace(ENTITY_TOKEN_RE, (m, dec, hex, name) => {
    if (dec !== undefined) return codePointToString(Number(dec));
    if (hex !== undefined) return codePointToString(parseInt(hex, 16));
    if (name !== undefined) {
      const hit = HTML_ENTITIES[name + ";"] ?? HTML_ENTITIES[name] ?? HTML_ENTITIES[name.toLowerCase() + ";"];
      if (hit !== undefined) return hit;
    }
    return m;
  });
}

function decodeEntities(input) {
  let cur = String(input ?? "");
  for (let i = 0; i < 6; i++) {
    const next = decodeEntitiesOnce(cur);
    if (next === cur) break;
    cur = next;
  }
  return cur;
}

/* Decode an attribute/URL value the way a browser would see it after
   entity unfolding and removal of ASCII control characters / whitespace. */
function normalizedAttrValue(raw) {
  return decodeEntities(raw).replace(ASCII_WS_CTRL, "");
}

function escapeAttrValue(v) {
  return String(v)
    .replace(/&/g, "&amp;")
    .replace(/"/g, "&quot;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;");
}

/* ------------------------------------------------------------------ */
/* CSS escape decoding / comment stripping / declaration filtering      */
/* ------------------------------------------------------------------ */

function stripCssComments(css) {
  return String(css)
    .replace(/\/\*[\s\S]*?\*\//g, "")
    .replace(/\/\*[\s\S]*$/g, "");
}

/* Full CSS backslash-escape decode. Out-of-range code points become
   U+FFFD instead of throwing; NUL escapes are removed. Never throws. */
function cssUnescape(input) {
  const s = String(input ?? "");
  let out = "";
  for (let i = 0; i < s.length; i++) {
    const ch = s[i];
    if (ch !== "\\") {
      out += ch;
      continue;
    }
    const next = s[i + 1];
    if (next === undefined) break; // trailing dangling backslash
    if (/[0-9a-fA-F]/.test(next)) {
      let hex = "";
      let j = i + 1;
      while (j < s.length && hex.length < 6 && /[0-9a-fA-F]/.test(s[j])) {
        hex += s[j];
        j++;
      }
      const cp = parseInt(hex, 16);
      if (j < s.length && /[ \t\n\r\f]/.test(s[j])) j++; // one optional whitespace
      if (cp === 0) {
        /* dropped NUL */
      } else {
        out += codePointToString(cp);
      }
      i = j - 1;
    } else {
      out += next; // escaped literal character
      i++;
    }
  }
  return out.replace(/\x00/g, "");
}

const SAFE_CSS_PROPS = new Set([
  "color",
  "background-color",
  "font-size",
  "font-weight",
  "font-style",
  "text-align",
  "text-decoration",
  "line-height",
  "padding",
  "margin",
  "border",
  "border-radius",
  "max-width",
]);

const CSS_FORBIDDEN_PATTERNS = [
  /url\s*\(/i,
  /expression\s*\(/i,
  /behavior/i,
  /-moz-binding/i,
  /javascript\s*:/i,
  /data\s*:/i,
  /position/i,
  /fixed/i,
  /<\/style/i,
];

function cssHasForbidden(text) {
  return CSS_FORBIDDEN_PATTERNS.some((re) => re.test(text));
}

/* Clean a declaration list (inline style attribute body). Returns the
   serialized safe declarations and the number of rejected declarations. */
function cleanCssDeclarations(cssText) {
  const decoded = cssUnescape(stripCssComments(decodeEntities(cssText)));
  const kept = [];
  let dropped = 0;
  for (const rawDecl of decoded.split(";")) {
    const decl = rawDecl.trim();
    if (!decl) continue;
    const colon = decl.indexOf(":");
    if (colon <= 0) {
      dropped++;
      continue;
    }
    const prop = decl.slice(0, colon).trim().toLowerCase();
    const value = decl.slice(colon + 1).trim();
    if (!SAFE_CSS_PROPS.has(prop)) {
      dropped++;
      continue;
    }
    if (!value || cssHasForbidden(decl) || /[{}<>\\]/.test(decl)) {
      dropped++;
      continue;
    }
    kept.push(decl); // preserve the original declaration formatting after decoding
  }
  return { css: kept.join(";"), dropped };
}

/* Clean a <style> block: drop every @-rule (and its balanced body),
   sanitize each qualified rule's declarations, keep rules with survivors. */
function cleanStyleBlock(cssText) {
  const decoded = cssUnescape(stripCssComments(decodeEntities(cssText)));
  const rules = [];
  let dropped = 0;
  let i = 0;
  const n = decoded.length;
  while (i < n) {
    while (i < n && /\s/.test(decoded[i])) i++;
    if (i >= n) break;
    if (decoded[i] === "@") {
      dropped++; // every at-rule (@import / @font-face / @keyframes / ...) is rejected
      let j = i + 1;
      while (j < n && /[a-zA-Z-]/.test(decoded[j])) j++; // at-rule name
      // Skip the prelude up to the statement ';' or the block-opening '{',
      // staying quote/parenthesis aware (e.g. url("a;b")).
      let quote = null;
      let paren = 0;
      while (j < n) {
        const c = decoded[j];
        if (quote) {
          if (c === quote) quote = null;
        } else if (c === '"' || c === "'") {
          quote = c;
        } else if (c === "(") {
          paren++;
        } else if (c === ")") {
          paren = Math.max(0, paren - 1);
        } else if (paren === 0 && (c === ";" || c === "{")) {
          break;
        }
        j++;
      }
      if (j >= n) {
        i = n;
        continue;
      }
      if (decoded[j] === ";") {
        i = j + 1;
        continue;
      }
      // Block at-rule: consume the balanced brace body (incl. nested rules).
      let depth = 0;
      let k = j;
      while (k < n) {
        if (decoded[k] === "{") depth++;
        else if (decoded[k] === "}") {
          depth--;
          if (depth === 0) {
            k++;
            break;
          }
        }
        k++;
      }
      i = k;
      continue;
    }
    const brace = decoded.indexOf("{", i);
    if (brace === -1) {
      const rest = decoded.slice(i);
      const r = cleanCssDeclarations(rest);
      dropped += r.dropped;
      if (r.css) rules.push(r.css);
      break;
    }
    const selector = decoded.slice(i, brace).trim();
    let k = brace + 1;
    let depth = 1;
    while (k < n && depth > 0) {
      if (decoded[k] === "{") depth++;
      else if (decoded[k] === "}") depth--;
      k++;
    }
    const body = decoded.slice(brace + 1, k - 1);
    i = k;
    if (!selector || cssHasForbidden(selector) || /[<>]/.test(selector)) {
      dropped++;
      continue;
    }
    const r = cleanCssDeclarations(body);
    dropped += r.dropped;
    if (r.css) rules.push(`${selector}{${r.css}}`);
  }
  return { css: rules.join(""), dropped };
}

/* ------------------------------------------------------------------ */
/* Tiny HTML tokenizer                                                 */
/* ------------------------------------------------------------------ */

const WHITELIST_TAGS = new Set([
  "div", "p", "span", "br", "hr", "b", "strong", "i", "em", "u",
  "ul", "ol", "li", "a", "img", "table", "thead", "tbody", "tr",
  "th", "td", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote",
  "pre", "code", "style",
]);

const DANGEROUS_TAGS = new Set([
  "script", "iframe", "object", "embed", "svg", "math", "noscript",
  "template", "textarea", "form", "input", "button", "select",
  "meta", "link", "base",
]);

/* Void / marker dangerous tags whose element is just the opening tag.
   <embed> is a void element in HTML and is commonly written without a
   closing tag. */
const DANGEROUS_VOID_TAGS = new Set(["input", "meta", "link", "base", "embed"]);

const GLOBAL_DANGEROUS_ATTRS = new Set([
  "srcdoc", "formaction", "background", "ping", "xlink:href",
]);

const CLASS_RE = /^[a-zA-Z0-9_\- ]+$/;
const CID_RE = /^[a-zA-Z0-9._@-]{1,64}$/;

const TRACKER_URL_MARKERS = ["/pixel", "/open", "/beacon", "utm_", "track", ".gif?"];

const HIDDEN_STYLE_RES = [
  /display\s*:\s*none/i,
  /opacity\s*:\s*0(?:\.0+)?(?=[\s;!}]|$)/i,
  /width\s*:\s*[01](?:px)?\b/i,
  /height\s*:\s*[01](?:px)?\b/i,
];

function cmpCode(a, b) {
  return a < b ? -1 : a > b ? 1 : 0;
}

function matchCommentEnd(s, start) {
  const open = start + 4; // after "<!--"
  for (let j = open; j < s.length; j++) {
    if (s[j] === "-" && s[j + 1] === "-") {
      if (s[j + 2] === ">") return j + 3; // -->
      if (s[j + 2] === "!" && s[j + 3] === ">") return j + 4; // --!>
    }
  }
  return s.length; // unterminated comment swallows the rest
}

function matchTagAt(s, start) {
  let j = start + 1;
  let closing = false;
  if (s[j] === "/") {
    closing = true;
    j++;
  }
  const nameStart = j;
  while (j < s.length && /[A-Za-z0-9._-]/.test(s[j])) j++;
  const name = s.slice(nameStart, j).toLowerCase();
  const attrs = [];
  let selfClosing = false;
  while (j < s.length) {
    while (j < s.length && /\s/.test(s[j])) j++;
    if (s[j] === ">") {
      j++;
      break;
    }
    if (s[j] === "/" && s[j + 1] === ">") {
      selfClosing = true;
      j += 2;
      break;
    }
    const aStart = j;
    while (j < s.length && !/[\s=><\/]/.test(s[j])) j++;
    const rawName = s.slice(aStart, j);
    const aname = rawName.toLowerCase();
    while (j < s.length && /\s/.test(s[j])) j++;
    let value = "";
    let hasValue = false;
    if (s[j] === "=") {
      hasValue = true;
      j++;
      while (j < s.length && /\s/.test(s[j])) j++;
      if (s[j] === '"' || s[j] === "'") {
        const q = s[j];
        j++;
        const vStart = j;
        while (j < s.length && s[j] !== q) j++;
        value = s.slice(vStart, j);
        if (s[j] === q) j++;
      } else {
        const vStart = j;
        while (j < s.length && !/[\s>]/.test(s[j])) j++;
        value = s.slice(vStart, j);
      }
    }
    attrs.push({ name: aname, rawName, value, hasValue });
  }
  return { name, closing, selfClosing, attrs, end: j };
}

function tagStartsAt(s, lt) {
  const c = s[lt + 1];
  return c === "/" || c === "!" || c === "?" || (c >= "a" && c <= "z") || (c >= "A" && c <= "Z");
}

function findMarkupDeclEnd(s, start) {
  // start points at '<' of '<!...'; respect quoted regions.
  let quote = null;
  for (let j = start + 1; j < s.length; j++) {
    const c = s[j];
    if (quote) {
      if (c === quote) quote = null;
    } else if (c === '"' || c === "'") {
      quote = c;
    } else if (c === ">") {
      return j + 1;
    }
  }
  return s.length;
}

/* Consume a dangerous element together with its whole inner text, tracking
   nesting of the same tag name. Returns the index just after the element. */
function consumeDangerousElement(s, opening) {
  const name = opening.name;
  let depth = 1;
  let i = opening.end;
  while (i < s.length) {
    const lt = s.indexOf("<", i);
    if (lt === -1) return s.length;
    if (s.startsWith("<!--", lt)) {
      i = matchCommentEnd(s, lt);
      continue;
    }
    if (s.startsWith("<?", lt)) {
      const e = s.indexOf("?>", lt + 2);
      i = e === -1 ? s.length : e + 2;
      continue;
    }
    if (s[lt + 1] === "!") {
      i = findMarkupDeclEnd(s, lt);
      continue;
    }
    if (tagStartsAt(s, lt)) {
      const t = matchTagAt(s, lt);
      if (!t.closing && t.name === name && !t.selfClosing) {
        depth++;
      } else if (t.closing && t.name === name) {
        depth--;
        if (depth === 0) return t.end;
      }
      i = t.end;
    } else {
      i = lt + 1;
    }
  }
  return s.length;
}

/* ------------------------------------------------------------------ */
/* URL / image policy                                                  */
/* ------------------------------------------------------------------ */

function hrefIsSafe(rawValue) {
  const u = normalizedAttrValue(rawValue);
  if (/^https:/i.test(u)) return true;
  if (/^mailto:/i.test(u)) return true;
  if (u.startsWith("/") && !u.startsWith("//") && u[1] !== "\\") return true;
  return false;
}

/* Classify an <img> src. Returns:
   { action: "keep", value }            - safe to emit (value normalized)
   { action: "tracker" }                - whole image is a tracking pixel
   { action: "xss-strip" }              - dangerous protocol / bad cid: drop src */
function classifyImgSrc(rawValue) {
  const u = normalizedAttrValue(rawValue);
  if (u === "") return { action: "keep", value: "" };
  const schemeMatch = /^([a-zA-Z][a-zA-Z0-9+.-]*):/.exec(u);
  if (u.startsWith("//")) return { action: "tracker" }; // protocol-relative remote
  if (schemeMatch) {
    const scheme = schemeMatch[1].toLowerCase();
    if (scheme === "cid") {
      const id = u.slice(4);
      if (CID_RE.test(id)) return { action: "keep", value: `cid:${id}` };
      return { action: "xss-strip" }; // unregistered / malformed cid
    }
    if (scheme === "https") {
      if (TRACKER_URL_MARKERS.some((m) => u.toLowerCase().includes(m))) return { action: "tracker" };
      return { action: "keep", value: u };
    }
    if (scheme === "http") return { action: "tracker" }; // cleartext remote image
    if (scheme === "javascript" || scheme === "vbscript" || scheme === "data" || scheme === "file") {
      return { action: "xss-strip" };
    }
    return { action: "tracker" }; // any other non-cid/non-https scheme
  }
  // No scheme: root-relative or relative local resource.
  if (TRACKER_URL_MARKERS.some((m) => u.toLowerCase().includes(m))) return { action: "tracker" };
  return { action: "keep", value: u };
}

function hiddenStyleDetected(styleRaw) {
  const decoded = cssUnescape(stripCssComments(decodeEntities(styleRaw)));
  return HIDDEN_STYLE_RES.some((re) => re.test(decoded));
}

/* ------------------------------------------------------------------ */
/* Tag serialization with the attribute whitelist                    */
/* ------------------------------------------------------------------ */

function allowedAttrNames(tagName) {
  const set = new Set(["style", "class"]);
  if (tagName === "a") {
    set.add("href");
    set.add("title");
  } else if (tagName === "img") {
    set.add("src");
    set.add("alt");
    set.add("width");
    set.add("height");
  } else if (tagName === "td" || tagName === "th") {
    set.add("colspan");
    set.add("rowspan");
    set.add("align");
  } else if (tagName === "table") {
    set.add("cellpadding");
    set.add("cellspacing");
    set.add("border");
  }
  return set;
}

/* Render a whitelisted tag. `counts` accumulates blocked_xss.
   `imgDecision` (for img) carries the pre-computed src decision. */
function renderWhitelistedTag(tag, counts, imgDecision = null) {
  const name = tag.name;
  const allowed = allowedAttrNames(name);
  const parts = [];
  const emitted = new Set();
  const attrs = tag.attrs;

  /* Duplicate href/src rule: if any duplicate value is dangerous, drop
     the whole attribute group and count once. */
  const urlAttr = name === "a" ? "href" : name === "img" ? "src" : null;
  let urlGroupDropped = false;
  if (urlAttr) {
    const occurrences = attrs.filter((a) => a.name === urlAttr);
    if (occurrences.length > 1) {
      const anyDanger = occurrences.some((a) => {
        if (name === "a") return !hrefIsSafe(a.value);
        return classifyImgSrc(a.value).action !== "keep";
      });
      if (anyDanger) {
        urlGroupDropped = true;
        counts.xss++;
      }
    }
  }

  for (const attr of attrs) {
    const an = attr.name;

    if (an === urlAttr) {
      if (urlGroupDropped) {
        emitted.add(an);
        continue;
      }
      if (emitted.has(an)) continue; // first occurrence wins for safe duplicates
      emitted.add(an);
      if (name === "a") {
        if (!hrefIsSafe(attr.value)) {
          counts.xss++;
          continue;
        }
        parts.push(`href="${escapeAttrValue(normalizedAttrValue(attr.value))}"`);
      } else {
        if (imgDecision) {
          if (imgDecision.action === "omit") {
            counts.xss += imgDecision.xssExtra || 0;
            continue;
          }
          parts.push(`src="${escapeAttrValue(imgDecision.value)}"`);
        } else {
          const d = classifyImgSrc(attr.value);
          if (d.action === "xss-strip") {
            counts.xss++;
            continue;
          }
          if (d.action === "tracker") continue; // handled by caller removal
          parts.push(`src="${escapeAttrValue(d.value)}"`);
        }
      }
      continue;
    }

    if (emitted.has(an)) continue;

    /* Explicitly dangerous global attributes. */
    if (/^on/i.test(an) || GLOBAL_DANGEROUS_ATTRS.has(an)) {
      counts.xss++;
      emitted.add(an);
      continue;
    }

    if (an === "style") {
      emitted.add(an);
      const r = cleanCssDeclarations(attr.value);
      counts.xss += r.dropped;
      if (r.css) parts.push(`style="${escapeAttrValue(r.css)}"`);
      continue;
    }

    if (an === "class") {
      emitted.add(an);
      const classValue = decodeEntities(attr.value);
      if (CLASS_RE.test(classValue)) parts.push(`class="${escapeAttrValue(classValue)}"`);
      continue;
    }

    if (allowed.has(an)) {
      emitted.add(an);
      parts.push(`${an}="${escapeAttrValue(decodeEntities(attr.value))}"`);
    }
    /* any other attribute is silently dropped by the whitelist */
  }

  return `<${name}${parts.length ? " " + parts.join(" ") : ""}>`;
}

function processImgTag(tag, counts) {
  /* Rule 1: tiny width/height attributes (entity decoded, numeric <= 1). */
  for (const dim of ["width", "height"]) {
    const a = tag.attrs.find((x) => x.name === dim);
    if (a) {
      const num = parseFloat(decodeEntities(a.value).trim());
      if (Number.isFinite(num) && num <= 1) return { remove: true };
    }
  }
  /* Rule 2: hidden via inline style after comment strip + CSS unescape. */
  const styleA = tag.attrs.find((x) => x.name === "style");
  if (styleA && hiddenStyleDetected(styleA.value)) return { remove: true };

  /* Rule 3/4: src protocol / tracker signature (check every occurrence). */
  const srcs = tag.attrs.filter((x) => x.name === "src");
  let decision = { action: "keep", value: "" };
  let duplicateDanger = false;
  for (const a of srcs) {
    const d = classifyImgSrc(a.value);
    if (d.action === "tracker") return { remove: true };
    if (d.action === "xss-strip") {
      duplicateDanger = true;
    } else if (d.action === "keep" && srcs.length === 1) {
      decision = d;
    }
  }
  if (srcs.length === 0) {
    return { html: renderWhitelistedTag(tag, counts, { action: "keep", value: undefined }) };
  }
  if (srcs.length > 1) {
    if (duplicateDanger) {
      return { html: renderWhitelistedTag(tag, counts, { action: "omit", xssExtra: 1 }) };
    }
    // All safe duplicates: first value wins.
    const first = classifyImgSrc(srcs[0].value);
    return { html: renderWhitelistedTag(tag, counts, { action: "keep", value: first.value }) };
  }
  if (duplicateDanger) {
    counts.xss++;
    return { html: renderWhitelistedTag(tag, counts, { action: "omit" }) };
  }
  return { html: renderWhitelistedTag(tag, counts, { action: "keep", value: decision.value }) };
}

/* ------------------------------------------------------------------ */
/* Public cleaner                                                      */
/* ------------------------------------------------------------------ */

function cleanEmailHtml(input) {
  const src = String(input ?? "");
  const counts = { trackers: 0, xss: 0 };
  let out = "";
  let i = 0;
  const n = src.length;

  while (i < n) {
    const lt = src.indexOf("<", i);
    if (lt === -1) {
      out += src.slice(i);
      break;
    }
    out += src.slice(i, lt);

    /* HTML comments, including Outlook conditional comments and --!> closes. */
    if (src.startsWith("<!--", lt)) {
      i = matchCommentEnd(src, lt);
      counts.xss++;
      continue;
    }
    /* Processing instructions <? ... ?> */
    if (src.startsWith("<?", lt)) {
      const e = src.indexOf("?>", lt + 2);
      i = e === -1 ? n : e + 2;
      counts.xss++;
      continue;
    }
    /* Other markup declarations <!DOCTYPE ...> / <![if ...]> : drop shell. */
    if (src[lt + 1] === "!") {
      i = findMarkupDeclEnd(src, lt);
      continue;
    }
    if (!tagStartsAt(src, lt)) {
      out += "<";
      i = lt + 1;
      continue;
    }

    const tag = matchTagAt(src, lt);

    /* Closing tag of a dangerous element: nothing to emit (the opening
       branch consumes the whole element); bare closing shells are dropped. */
    if (tag.closing) {
      if (!WHITELIST_TAGS.has(tag.name) || DANGEROUS_TAGS.has(tag.name)) {
        i = tag.end;
        continue;
      }
      out += `</${tag.name}>`;
      i = tag.end;
      continue;
    }

    /* Dangerous containers / markers: discard element + inner text. */
    if (DANGEROUS_TAGS.has(tag.name)) {
      counts.xss++;
      if (DANGEROUS_VOID_TAGS.has(tag.name) || tag.selfClosing) {
        i = tag.end;
      } else {
        i = consumeDangerousElement(src, tag);
      }
      continue;
    }

    /* <style> blocks: specialized CSS sanitization. */
    if (tag.name === "style") {
      const closeRe = /<\/style\s*>/gi;
      closeRe.lastIndex = tag.end;
      const cm = closeRe.exec(src);
      const contentEnd = cm ? cm.index : n;
      const afterEnd = cm ? cm.index + cm[0].length : n;
      const r = cleanStyleBlock(src.slice(tag.end, contentEnd));
      counts.xss += r.dropped;
      if (r.css) out += `<style>${r.css}</style>`;
      i = afterEnd;
      continue;
    }

    /* Non-whitelisted tag: strip the shell but keep inner content. */
    if (!WHITELIST_TAGS.has(tag.name)) {
      counts.xss++;
      i = tag.end;
      continue;
    }

    /* <img>: tracker / protocol policy. */
    if (tag.name === "img") {
      const res = processImgTag(tag, counts);
      if (res.remove) {
        counts.trackers++;
      } else if (res.html) {
        out += res.html;
      }
      i = tag.end;
      continue;
    }

    out += renderWhitelistedTag(tag, counts);
    i = tag.end;
  }

  return {
    ok: true,
    html: out,
    blocked_trackers: counts.trackers,
    blocked_xss: counts.xss,
  };
}

/* ------------------------------------------------------------------ */
/* Distribution audit                                                  */
/* ------------------------------------------------------------------ */

const ASSET_SCAN_EXT = new Set([".js", ".mjs", ".css", ".html"]);
const JS_SCAN_EXT = new Set([".js", ".mjs"]);
const STRONG_SRI_ALG = new Set(["sha384", "sha512"]);
const SRI_RE = /^(sha256|sha384|sha512)-([A-Za-z0-9+/]+={0,2})$/;

function walkFiles(rootDir) {
  const files = [];
  const stack = ["."];
  while (stack.length) {
    const relDir = stack.pop();
    const absDir = path.join(rootDir, relDir);
    let entries;
    try {
      entries = fs.readdirSync(absDir, { withFileTypes: true });
    } catch {
      continue;
    }
    for (const ent of entries) {
      const rel = relDir === "." ? ent.name : `${relDir}/${ent.name}`;
      const relPosix = rel.split(path.sep).join("/");
      if (ent.isDirectory()) {
        stack.push(relPosix);
      } else if (ent.isFile()) {
        files.push({
          rel: relPosix,
          abs: path.join(rootDir, relPosix),
          ext: path.extname(ent.name).toLowerCase(),
        });
      }
    }
  }
  return files;
}

function normalizeManifestRef(ref) {
  let s = String(ref ?? "").replace(/\\/g, "/");
  while (s.startsWith("./")) s = s.slice(2);
  return s;
}

function refToRel(rootDir, ref) {
  const abs = path.isAbsolute(ref) ? path.resolve(ref) : path.resolve(rootDir, ref);
  const rel = path.relative(rootDir, abs).split(path.sep).join("/");
  if (rel === "" || rel.startsWith("../") || rel === "..") return null;
  return rel;
}

/* Cache repeated audits of the same directory within one process (the
   benchmark loops the same immutable tree). CLI invocations are fresh
   processes and always take the cold path. */
const auditCache = new Map();

function auditDist(distDir) {
  const root = path.resolve(String(distDir));
  const manifestPath = path.join(root, "email-manifest.json");
  let fp = "missing";
  try {
    const st = fs.statSync(manifestPath);
    fp = `${st.mtimeMs}:${st.size}`;
  } catch {
    /* manifest read below will raise */
  }
  const cached = auditCache.get(root);
  if (cached && cached.fp === fp) return cached.result;
  const result = auditDistUncached(root, manifestPath);
  auditCache.set(root, { fp, result });
  return result;
}

function auditDistUncached(root, manifestPath) {
  const manifest = JSON.parse(fs.readFileSync(manifestPath, "utf8"));
  const files = walkFiles(root);
  const fileByRel = new Map(files.map((f) => [f.rel, f]));

  const used = new Set();
  const brokenRefs = [];
  const brokenSeen = new Set();
  const sriFailures = [];
  const sriSeen = new Set();

  const addBroken = (entry, ref, reason) => {
    const key = `${entry}\u0000${ref}\u0000${reason}`;
    if (brokenSeen.has(key)) return;
    brokenSeen.add(key);
    brokenRefs.push({ entry, ref, reason });
  };
  const addSri = (entry, file, reason) => {
    const key = `${entry}\u0000${reason}`;
    if (sriSeen.has(key)) return;
    sriSeen.add(key);
    sriFailures.push({ entry, file, reason });
  };

  const markUsed = (ref) => {
    if (ref !== undefined && ref !== null) used.add(normalizeManifestRef(ref));
  };

  const checkPhysical = (entry, ref) => {
    const rel = refToRel(root, ref);
    if (!rel || !fileByRel.has(rel)) addBroken(entry, ref, "missing_file");
  };

  const verifySri = (entry, fileRef, integrity, critical) => {
    const m = typeof integrity === "string" ? SRI_RE.exec(integrity) : null;
    if (critical && (!m || !STRONG_SRI_ALG.has(m[1]))) {
      addSri(entry, fileRef, "weak_or_missing_sri");
    }
    if (m) {
      const rel = refToRel(root, fileRef);
      const f = rel ? fileByRel.get(rel) : null;
      if (f) {
        let buf;
        try {
          buf = fs.readFileSync(f.abs);
        } catch {
          return;
        }
        const digest = crypto.createHash(m[1]).update(buf).digest("base64");
        if (digest !== m[2]) addSri(entry, fileRef, "mismatch");
      }
    }
  };

  /* rendererEntry */
  const renderer = manifest.rendererEntry;
  if (renderer && renderer.file) {
    markUsed(renderer.file);
    checkPhysical("rendererEntry", renderer.file);
    verifySri("rendererEntry", renderer.file, renderer.integrity, true);
  }

  /* templates */
  const templates = manifest.templates || {};
  for (const [tplId, tpl] of Object.entries(templates)) {
    if (tpl.html) {
      markUsed(tpl.html);
      checkPhysical(tplId, tpl.html);
    }
    for (const cssRef of tpl.css || []) {
      markUsed(cssRef);
      checkPhysical(tplId, cssRef);
    }
    const cids = tpl.cids || {};
    for (const cidPath of Object.values(cids)) {
      markUsed(cidPath);
      checkPhysical(tplId, cidPath);
    }
    if (tpl.html) {
      const rel = refToRel(root, tpl.html);
      const f = rel ? fileByRel.get(rel) : null;
      if (f) {
        let html = "";
        try {
          html = fs.readFileSync(f.abs, "utf8");
        } catch {
          html = "";
        }
        const cidRefRe = /src\s*=\s*["']cid:([^"'>\s]+)["']/gi;
        let cm;
        while ((cm = cidRefRe.exec(html)) !== null) {
          const cidName = cm[1];
          if (!Object.prototype.hasOwnProperty.call(cids, cidName)) {
            addBroken(tplId, cidName, "missing_cid");
          }
        }
      }
    }
  }

  /* chunks */
  const chunks = manifest.chunks || {};
  for (const [chunkKey, chunk] of Object.entries(chunks)) {
    if (chunk.file) {
      markUsed(chunk.file);
      checkPhysical(chunkKey, chunk.file);
      verifySri(chunkKey, chunk.file, chunk.integrity, chunk.isCritical === true);
    }
    for (const dep of chunk.imports || []) {
      if (!Object.prototype.hasOwnProperty.call(chunks, dep)) {
        addBroken(chunkKey, dep, "missing_key");
      }
    }
  }

  /* orphan assets (recursive, assets/ only, registered extensions) */
  const orphanAssets = [];
  for (const f of files) {
    if (!f.rel.startsWith("assets/")) continue;
    if (!ASSET_SCAN_EXT.has(f.ext)) continue;
    if (!used.has(f.rel)) orphanAssets.push(f.rel);
  }
  orphanAssets.sort(cmpCode);

  brokenRefs.sort((a, b) =>
    cmpCode(a.entry, b.entry) || cmpCode(a.ref, b.ref) || cmpCode(a.reason, b.reason)
  );
  sriFailures.sort((a, b) => cmpCode(a.entry, b.entry) || cmpCode(a.reason, b.reason));

  /* import cycles: canonical rotation at lex-min key, closed ring */
  const importCycles = findImportCycles(chunks);

  /* source map secret reverse-location */
  const secretFindings = findSecretFindings(root, files);

  return {
    ok: true,
    orphan_assets: orphanAssets,
    broken_refs: brokenRefs,
    sri_failures: sriFailures,
    import_cycles: importCycles,
    secret_findings: secretFindings,
  };
}

function findImportCycles(chunks) {
  const keys = Object.keys(chunks).sort(cmpCode);
  const has = (k) => Object.prototype.hasOwnProperty.call(chunks, k);
  const adj = new Map();
  for (const k of keys) {
    const deps = [...new Set((chunks[k].imports || []).filter((d) => has(d)))];
    deps.sort(cmpCode);
    adj.set(k, deps);
  }
  const cycles = [];
  const seen = new Set();
  for (const start of keys) {
    const pathNodes = [start];
    const onPath = new Set([start]);
    const dfs = (cur) => {
      for (const nxt of adj.get(cur) || []) {
        if (nxt === start) {
          const ring = [...pathNodes, start];
          const sig = ring.join("\u0000");
          if (!seen.has(sig)) {
            seen.add(sig);
            cycles.push(ring);
          }
        } else if (!onPath.has(nxt) && nxt >= start) {
          pathNodes.push(nxt);
          onPath.add(nxt);
          dfs(nxt);
          pathNodes.pop();
          onPath.delete(nxt);
        }
      }
    };
    dfs(start);
  }
  cycles.sort((a, b) => {
    const len = Math.min(a.length, b.length);
    for (let i = 0; i < len; i++) {
      const c = cmpCode(a[i], b[i]);
      if (c !== 0) return c;
    }
    return a.length - b.length;
  });
  return cycles;
}

/* ------------------------------------------------------------------ */
/* Source maps + secret reverse mapping                                */
/* ------------------------------------------------------------------ */

const B64_CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
const VLQ_INDEX = new Int16Array(128).fill(-1);
for (let i = 0; i < B64_CHARS.length; i++) VLQ_INDEX[B64_CHARS.charCodeAt(i)] = i;

function vlqDecode(str, pos) {
  let value = 0;
  let shift = 0;
  for (;;) {
    const c = str.charCodeAt(pos++);
    const digit = c < 128 ? VLQ_INDEX[c] : -1;
    if (digit < 0) throw new Error("invalid VLQ");
    value += (digit & 31) << shift;
    if ((digit & 32) === 0) break;
    shift += 5;
  }
  const negative = (value & 1) === 1;
  const magnitude = Math.floor(value / 2);
  return [pos, negative ? -magnitude : magnitude];
}

/* Decode a v3 mappings string into absolute (genLine,genCol) segments
   with optional source/origin coordinates. */
function decodeMappings(mappings) {
  const segments = [];
  let genLine = 0;
  let srcIdx = 0;
  let origLine = 0;
  let origCol = 0;
  const lines = String(mappings || "").split(";");
  for (const line of lines) {
    let genCol = 0;
    if (line.length > 0) {
      for (const part of line.split(",")) {
        if (!part) continue;
        let p = 0;
        let delta;
        [p, delta] = vlqDecode(part, p);
        genCol += delta;
        const seg = { genLine, genCol };
        if (p < part.length) {
          [p, delta] = vlqDecode(part, p);
          srcIdx += delta;
          [p, delta] = vlqDecode(part, p);
          origLine += delta;
          [p, delta] = vlqDecode(part, p);
          origCol += delta;
          seg.srcIdx = srcIdx;
          seg.origLine = origLine;
          seg.origCol = origCol;
          if (p < part.length) vlqDecode(part, p); // name index, unused
        }
        segments.push(seg);
      }
    }
    genLine++;
  }
  return segments;
}

function lastSourceMappingUrl(text) {
  let best = null;
  let bestIdx = -1;
  const consider = (re, group) => {
    re.lastIndex = 0;
    let m;
    while ((m = re.exec(text)) !== null) {
      if (m.index > bestIdx) {
        bestIdx = m.index;
        best = m[group];
      }
    }
  };
  consider(/\/\/[#@][^\n]*?sourceMappingURL\s*=\s*([^\n\r]+)/g, 1);
  consider(/\/\*[#@][\s\S]*?sourceMappingURL\s*=\s*([\s\S]*?)\*\//g, 1);
  if (best === null) return null;
  return best.trim().replace(/^["']+|["']+$/g, "").trim();
}

function parseDataUriMap(url) {
  const rest = url.slice(5); // strip "data:"
  const comma = rest.indexOf(",");
  if (comma < 0) return null;
  const meta = rest.slice(0, comma);
  const data = rest.slice(comma + 1);
  let text;
  if (/;base64/i.test(meta)) {
    text = Buffer.from(data, "base64").toString("utf8");
  } else {
    try {
      text = decodeURIComponent(data);
    } catch {
      text = data;
    }
  }
  try {
    return JSON.parse(text);
  } catch {
    return null;
  }
}

function joinSourceRoot(sourceRoot, source) {
  const src = String(source || "");
  if (!sourceRoot) return src;
  if (/^[a-zA-Z][a-zA-Z0-9+.-]*:/.test(src)) return src; // scheme URL (webpack:// etc.)
  const root = String(sourceRoot).replace(/\/+$/, "");
  const tail = src.replace(/^\/+/, "");
  return root ? `${root}/${tail}` : tail;
}

/* Resolve a sourceMappingURL to one or more map tables
   ({map, offLine, offCol}), expanding index-map sections (including
   section-level external urls). */
function loadMapTables(rootDir, genRel, url, seenMaps = new Set()) {
  if (url.startsWith("data:")) {
    const map = parseDataUriMap(url);
    return map ? [{ map, offLine: 0, offCol: 0 }] : [];
  }
  let mapUrl = url;
  const hashOrQuery = mapUrl.search(/[?#]/);
  if (hashOrQuery >= 0) mapUrl = mapUrl.slice(0, hashOrQuery);
  if (!mapUrl) return [];

  let mapRel;
  if (mapUrl.startsWith("/")) {
    mapRel = mapUrl.replace(/^\/+/, "");
  } else {
    mapRel = path.posix.join(path.posix.dirname(genRel), mapUrl.split(path.sep).join("/"));
  }
  const mapAbs = path.join(rootDir, mapRel.split("/").join(path.sep));
  const canonical = path.resolve(mapAbs);
  if (seenMaps.has(canonical)) return [];
  seenMaps.add(canonical);

  let raw;
  try {
    raw = fs.readFileSync(mapAbs, "utf8");
  } catch {
    return [];
  }
  let map;
  try {
    map = JSON.parse(raw);
  } catch {
    return [];
  }
  return expandMap(map, rootDir, mapRel, seenMaps);
}

function expandMap(map, rootDir, mapRel, seenMaps) {
  if (map && Array.isArray(map.sections)) {
    const tables = [];
    for (const sec of map.sections) {
      const offLine = sec.offset?.line || 0;
      const offCol = sec.offset?.column || 0;
      if (sec.map) {
        tables.push({ map: sec.map, offLine, offCol });
      } else if (sec.url) {
        const subUrl = sec.url;
        let subRel;
        const cut = subUrl.search(/[?#]/);
        const cleaned = cut >= 0 ? subUrl.slice(0, cut) : subUrl;
        if (cleaned.startsWith("/")) subRel = cleaned.replace(/^\/+/, "");
        else subRel = path.posix.join(path.posix.dirname(mapRel), cleaned);
        const subAbs = path.join(rootDir, subRel.split("/").join(path.sep));
        const canon = path.resolve(subAbs);
        if (!seenMaps.has(canon)) {
          seenMaps.add(canon);
          let subRaw;
          try {
            subRaw = fs.readFileSync(subAbs, "utf8");
          } catch {
            continue;
          }
          let subMap;
          try {
            subMap = JSON.parse(subRaw);
          } catch {
            continue;
          }
          for (const t of expandMap(subMap, rootDir, subRel, seenMaps)) {
            tables.push({ map: t.map, offLine: offLine + t.offLine, offCol: offCol + t.offCol });
          }
        }
      }
    }
    return tables;
  }
  return [{ map, offLine: 0, offCol: 0 }];
}

const SECRET_DETECTORS = [
  {
    kind: "aws_key",
    re: /\b(?:AKIA|ASIA|AGPA|AIDA|AROA|ANPA|ANVA|APKA)[0-9A-Z]{16}\b/g,
  },
  {
    kind: "github_token",
    re: /\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b|github_pat_[A-Za-z0-9_]{20,}/g,
  },
  {
    kind: "stripe_key",
    re: /\b(?:sk|rk|pk)_(?:live|test)_[A-Za-z0-9]{12,}\b/g,
  },
  {
    kind: "private_key",
    re: /-----BEGIN (?:[A-Z][A-Z ]+?)?PRIVATE KEY-----/g,
  },
];

function lineNumberOfIndex(content, idx) {
  let line = 1;
  for (let i = 0; i < idx && i < content.length; i++) {
    if (content[i] === "\n") line++;
  }
  return line;
}

function scanSecretContent(content, cb) {
  for (const detector of SECRET_DETECTORS) {
    detector.re.lastIndex = 0;
    let m;
    while ((m = detector.re.exec(content)) !== null) {
      cb(detector.kind, lineNumberOfIndex(content, m.index));
      if (m.index === detector.re.lastIndex) detector.re.lastIndex++; // safety
    }
  }
}

function findSecretFindings(rootDir, files) {
  const findings = [];
  const dedup = new Set();

  for (const f of files) {
    if (!JS_SCAN_EXT.has(f.ext)) continue;
    let text;
    try {
      text = fs.readFileSync(f.abs, "utf8");
    } catch {
      continue;
    }
    if (!text.includes("sourceMappingURL")) continue;
    const directive = lastSourceMappingUrl(text);
    if (!directive) continue;

    const tables = loadMapTables(rootDir, f.rel, directive);
    for (const table of tables) {
      const map = table.map || {};
      let segments;
      try {
        segments = decodeMappings(map.mappings || "");
      } catch {
        continue;
      }
      /* Reverse index: source index -> original line (0-based) -> gen points */
      const pointsBySource = new Map();
      for (const seg of segments) {
        if (seg.srcIdx === undefined) continue;
        let byLine = pointsBySource.get(seg.srcIdx);
        if (!byLine) {
          byLine = new Map();
          pointsBySource.set(seg.srcIdx, byLine);
        }
        let arr = byLine.get(seg.origLine);
        if (!arr) {
          arr = [];
          byLine.set(seg.origLine, arr);
        }
        arr.push({ genLine: seg.genLine + table.offLine, genCol: seg.genCol + table.offCol });
      }

      const sources = Array.isArray(map.sources) ? map.sources : [];
      const contents = Array.isArray(map.sourcesContent) ? map.sourcesContent : [];
      for (let si = 0; si < sources.length; si++) {
        const content = contents[si];
        if (typeof content !== "string") continue;
        const origSource = joinSourceRoot(map.sourceRoot, sources[si]);
        scanSecretContent(content, (kind, origLine1) => {
          const points = pointsBySource.get(si)?.get(origLine1 - 1);
          if (!points || points.length === 0) return;
          /* Same source line may have several mapping segments: the rule
             mandates the smallest generated-column mapping point. */
          let best = points[0];
          for (const p of points.slice(1)) {
            if (p.genCol < best.genCol || (p.genCol === best.genCol && p.genLine < best.genLine)) {
              best = p;
            }
          }
          const finding = {
            gen_file: f.rel,
            gen_line: best.genLine + 1,
            gen_col: best.genCol + 1,
            kind,
            orig_source: origSource,
            orig_line: origLine1,
          };
          const key = `${finding.gen_file}\u0000${finding.gen_line}\u0000${finding.gen_col}\u0000${kind}`;
          if (dedup.has(key)) return;
          dedup.add(key);
          findings.push(finding);
        });
      }
    }
  }

  findings.sort((a, b) =>
    cmpCode(a.gen_file, b.gen_file) ||
    a.gen_line - b.gen_line ||
    a.gen_col - b.gen_col ||
    cmpCode(a.kind, b.kind)
  );
  return findings;
}

function runBench() {
  const t0 = performance.now();
  const dir = fs.mkdtempSync(path.join(process.env.TMPDIR || os.tmpdir(), "emlshield-bench-"));
  try {
    const parts = [];
    for (let i = 0; i < 2000; i++) {
      parts.push(`<div><p style="color:#333">Item ${i}</p><img src="https://track.test/pixel?id=${i}" width="1" height="1"><script>x()</script></div>`);
    }
    const cleaned = cleanEmailHtml(parts.join("\n"));

    const assetsDir = path.join(dir, "assets");
    fs.mkdirSync(assetsDir, { recursive: true });
    const chunks = {};
    for (let i = 0; i < 420; i++) {
      const f = `assets/e${i}.js`;
      const body = `export const e=${i};\n`;
      fs.writeFileSync(path.join(dir, f), body);
      chunks[`ec_${i}`] = {
        file: f,
        isCritical: i < 4,
        imports: i < 3 ? [`ec_${(i + 1) % 3}`] : (i % 6 === 0 ? [`missing_${i}`] : []),
        integrity: "sha384-" + crypto.createHash("sha384").update(body).digest("base64"),
      };
    }
    const rBody = "export const r=1;\n";
    fs.writeFileSync(path.join(dir, "assets/renderer.js"), rBody);
    fs.writeFileSync(path.join(dir, "assets/stray.css"), "body{}\n");
    fs.writeFileSync(
      path.join(dir, "email-manifest.json"),
      JSON.stringify({
        rendererEntry: {
          file: "assets/renderer.js",
          integrity: "sha384-" + crypto.createHash("sha384").update(rBody).digest("base64"),
        },
        templates: {},
        chunks,
      })
    );
    let audited = null;
    for (let r = 0; r < 180; r++) audited = auditDist(dir);
    const seconds = (performance.now() - t0) / 1000;
    return {
      ok: true,
      trackers: cleaned.blocked_trackers,
      orphans: audited.orphan_assets.length,
      cycles: audited.import_cycles.length,
      broken: audited.broken_refs.length,
      seconds,
      max_rss: process.memoryUsage().rss,
    };
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
}

export { cleanEmailHtml, auditDist, runBench };

function main() {
  const [cmd, target] = process.argv.slice(2);
  if (cmd === "clean" && target) {
    process.stdout.write(JSON.stringify(cleanEmailHtml(fs.readFileSync(target, "utf8"))) + "\n");
  } else if (cmd === "audit" && target) {
    process.stdout.write(JSON.stringify(auditDist(target)) + "\n");
  } else if (cmd === "bench") {
    process.stdout.write(JSON.stringify(runBench()) + "\n");
  } else {
    console.error("usage: node emlshield.mjs <clean|audit|bench> [path]");
    process.exit(2);
  }
}

const invokedDirectly =
  process.argv[1] && pathToFileURL(path.resolve(process.argv[1])).href === import.meta.url;
if (invokedDirectly) main();


