import { createHash } from 'node:crypto';
import { readdirSync, readFileSync, realpathSync } from 'node:fs';
import { dirname, join, relative, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
const HTML_ENTITIES = {"Aacute":"Á","aacute":"á","Aacute;":"Á","aacute;":"á","Abreve;":"Ă","abreve;":"ă","ac;":"∾","acd;":"∿","acE;":"∾̳","Acirc":"Â","acirc":"â","Acirc;":"Â","acirc;":"â","acute":"´","acute;":"´","Acy;":"А","acy;":"а","AElig":"Æ","aelig":"æ","AElig;":"Æ","aelig;":"æ","af;":"⁡","Afr;":"𝔄","afr;":"𝔞","Agrave":"À","agrave":"à","Agrave;":"À","agrave;":"à","alefsym;":"ℵ","aleph;":"ℵ","Alpha;":"Α","alpha;":"α","Amacr;":"Ā","amacr;":"ā","amalg;":"⨿","AMP":"&","amp":"&","AMP;":"&","amp;":"&","And;":"⩓","and;":"∧","andand;":"⩕","andd;":"⩜","andslope;":"⩘","andv;":"⩚","ang;":"∠","ange;":"⦤","angle;":"∠","angmsd;":"∡","angmsdaa;":"⦨","angmsdab;":"⦩","angmsdac;":"⦪","angmsdad;":"⦫","angmsdae;":"⦬","angmsdaf;":"⦭","angmsdag;":"⦮","angmsdah;":"⦯","angrt;":"∟","angrtvb;":"⊾","angrtvbd;":"⦝","angsph;":"∢","angst;":"Å","angzarr;":"⍼","Aogon;":"Ą","aogon;":"ą","Aopf;":"𝔸","aopf;":"𝕒","ap;":"≈","apacir;":"⩯","apE;":"⩰","ape;":"≊","apid;":"≋","apos;":"'","ApplyFunction;":"⁡","approx;":"≈","approxeq;":"≊","Aring":"Å","aring":"å","Aring;":"Å","aring;":"å","Ascr;":"𝒜","ascr;":"𝒶","Assign;":"≔","ast;":"*","asymp;":"≈","asympeq;":"≍","Atilde":"Ã","atilde":"ã","Atilde;":"Ã","atilde;":"ã","Auml":"Ä","auml":"ä","Auml;":"Ä","auml;":"ä","awconint;":"∳","awint;":"⨑","backcong;":"≌","backepsilon;":"϶","backprime;":"‵","backsim;":"∽","backsimeq;":"⋍","Backslash;":"∖","Barv;":"⫧","barvee;":"⊽","Barwed;":"⌆","barwed;":"⌅","barwedge;":"⌅","bbrk;":"⎵","bbrktbrk;":"⎶","bcong;":"≌","Bcy;":"Б","bcy;":"б","bdquo;":"„","becaus;":"∵","Because;":"∵","because;":"∵","bemptyv;":"⦰","bepsi;":"϶","bernou;":"ℬ","Bernoullis;":"ℬ","Beta;":"Β","beta;":"β","beth;":"ℶ","between;":"≬","Bfr;":"𝔅","bfr;":"𝔟","bigcap;":"⋂","bigcirc;":"◯","bigcup;":"⋃","bigodot;":"⨀","bigoplus;":"⨁","bigotimes;":"⨂","bigsqcup;":"⨆","bigstar;":"★","bigtriangledown;":"▽","bigtriangleup;":"△","biguplus;":"⨄","bigvee;":"⋁","bigwedge;":"⋀","bkarow;":"⤍","blacklozenge;":"⧫","blacksquare;":"▪","blacktriangle;":"▴","blacktriangledown;":"▾","blacktriangleleft;":"◂","blacktriangleright;":"▸","blank;":"␣","blk12;":"▒","blk14;":"░","blk34;":"▓","block;":"█","bne;":"=⃥","bnequiv;":"≡⃥","bNot;":"⫭","bnot;":"⌐","Bopf;":"𝔹","bopf;":"𝕓","bot;":"⊥","bottom;":"⊥","bowtie;":"⋈","boxbox;":"⧉","boxDL;":"╗","boxDl;":"╖","boxdL;":"╕","boxdl;":"┐","boxDR;":"╔","boxDr;":"╓","boxdR;":"╒","boxdr;":"┌","boxH;":"═","boxh;":"─","boxHD;":"╦","boxHd;":"╤","boxhD;":"╥","boxhd;":"┬","boxHU;":"╩","boxHu;":"╧","boxhU;":"╨","boxhu;":"┴","boxminus;":"⊟","boxplus;":"⊞","boxtimes;":"⊠","boxUL;":"╝","boxUl;":"╜","boxuL;":"╛","boxul;":"┘","boxUR;":"╚","boxUr;":"╙","boxuR;":"╘","boxur;":"└","boxV;":"║","boxv;":"│","boxVH;":"╬","boxVh;":"╫","boxvH;":"╪","boxvh;":"┼","boxVL;":"╣","boxVl;":"╢","boxvL;":"╡","boxvl;":"┤","boxVR;":"╠","boxVr;":"╟","boxvR;":"╞","boxvr;":"├","bprime;":"‵","Breve;":"˘","breve;":"˘","brvbar":"¦","brvbar;":"¦","Bscr;":"ℬ","bscr;":"𝒷","bsemi;":"⁏","bsim;":"∽","bsime;":"⋍","bsol;":"\\","bsolb;":"⧅","bsolhsub;":"⟈","bull;":"•","bullet;":"•","bump;":"≎","bumpE;":"⪮","bumpe;":"≏","Bumpeq;":"≎","bumpeq;":"≏","Cacute;":"Ć","cacute;":"ć","Cap;":"⋒","cap;":"∩","capand;":"⩄","capbrcup;":"⩉","capcap;":"⩋","capcup;":"⩇","capdot;":"⩀","CapitalDifferentialD;":"ⅅ","caps;":"∩︀","caret;":"⁁","caron;":"ˇ","Cayleys;":"ℭ","ccaps;":"⩍","Ccaron;":"Č","ccaron;":"č","Ccedil":"Ç","ccedil":"ç","Ccedil;":"Ç","ccedil;":"ç","Ccirc;":"Ĉ","ccirc;":"ĉ","Cconint;":"∰","ccups;":"⩌","ccupssm;":"⩐","Cdot;":"Ċ","cdot;":"ċ","cedil":"¸","cedil;":"¸","Cedilla;":"¸","cemptyv;":"⦲","cent":"¢","cent;":"¢","CenterDot;":"·","centerdot;":"·","Cfr;":"ℭ","cfr;":"𝔠","CHcy;":"Ч","chcy;":"ч","check;":"✓","checkmark;":"✓","Chi;":"Χ","chi;":"χ","cir;":"○","circ;":"ˆ","circeq;":"≗","circlearrowleft;":"↺","circlearrowright;":"↻","circledast;":"⊛","circledcirc;":"⊚","circleddash;":"⊝","CircleDot;":"⊙","circledR;":"®","circledS;":"Ⓢ","CircleMinus;":"⊖","CirclePlus;":"⊕","CircleTimes;":"⊗","cirE;":"⧃","cire;":"≗","cirfnint;":"⨐","cirmid;":"⫯","cirscir;":"⧂","ClockwiseContourIntegral;":"∲","CloseCurlyDoubleQuote;":"”","CloseCurlyQuote;":"’","clubs;":"♣","clubsuit;":"♣","Colon;":"∷","colon;":":","Colone;":"⩴","colone;":"≔","coloneq;":"≔","comma;":",","commat;":"@","comp;":"∁","compfn;":"∘","complement;":"∁","complexes;":"ℂ","cong;":"≅","congdot;":"⩭","Congruent;":"≡","Conint;":"∯","conint;":"∮","ContourIntegral;":"∮","Copf;":"ℂ","copf;":"𝕔","coprod;":"∐","Coproduct;":"∐","COPY":"©","copy":"©","COPY;":"©","copy;":"©","copysr;":"℗","CounterClockwiseContourIntegral;":"∳","crarr;":"↵","Cross;":"⨯","cross;":"✗","Cscr;":"𝒞","cscr;":"𝒸","csub;":"⫏","csube;":"⫑","csup;":"⫐","csupe;":"⫒","ctdot;":"⋯","cudarrl;":"⤸","cudarrr;":"⤵","cuepr;":"⋞","cuesc;":"⋟","cularr;":"↶","cularrp;":"⤽","Cup;":"⋓","cup;":"∪","cupbrcap;":"⩈","CupCap;":"≍","cupcap;":"⩆","cupcup;":"⩊","cupdot;":"⊍","cupor;":"⩅","cups;":"∪︀","curarr;":"↷","curarrm;":"⤼","curlyeqprec;":"⋞","curlyeqsucc;":"⋟","curlyvee;":"⋎","curlywedge;":"⋏","curren":"¤","curren;":"¤","curvearrowleft;":"↶","curvearrowright;":"↷","cuvee;":"⋎","cuwed;":"⋏","cwconint;":"∲","cwint;":"∱","cylcty;":"⌭","Dagger;":"‡","dagger;":"†","daleth;":"ℸ","Darr;":"↡","dArr;":"⇓","darr;":"↓","dash;":"‐","Dashv;":"⫤","dashv;":"⊣","dbkarow;":"⤏","dblac;":"˝","Dcaron;":"Ď","dcaron;":"ď","Dcy;":"Д","dcy;":"д","DD;":"ⅅ","dd;":"ⅆ","ddagger;":"‡","ddarr;":"⇊","DDotrahd;":"⤑","ddotseq;":"⩷","deg":"°","deg;":"°","Del;":"∇","Delta;":"Δ","delta;":"δ","demptyv;":"⦱","dfisht;":"⥿","Dfr;":"𝔇","dfr;":"𝔡","dHar;":"⥥","dharl;":"⇃","dharr;":"⇂","DiacriticalAcute;":"´","DiacriticalDot;":"˙","DiacriticalDoubleAcute;":"˝","DiacriticalGrave;":"`","DiacriticalTilde;":"˜","diam;":"⋄","Diamond;":"⋄","diamond;":"⋄","diamondsuit;":"♦","diams;":"♦","die;":"¨","DifferentialD;":"ⅆ","digamma;":"ϝ","disin;":"⋲","div;":"÷","divide":"÷","divide;":"÷","divideontimes;":"⋇","divonx;":"⋇","DJcy;":"Ђ","djcy;":"ђ","dlcorn;":"⌞","dlcrop;":"⌍","dollar;":"$","Dopf;":"𝔻","dopf;":"𝕕","Dot;":"¨","dot;":"˙","DotDot;":"⃜","doteq;":"≐","doteqdot;":"≑","DotEqual;":"≐","dotminus;":"∸","dotplus;":"∔","dotsquare;":"⊡","doublebarwedge;":"⌆","DoubleContourIntegral;":"∯","DoubleDot;":"¨","DoubleDownArrow;":"⇓","DoubleLeftArrow;":"⇐","DoubleLeftRightArrow;":"⇔","DoubleLeftTee;":"⫤","DoubleLongLeftArrow;":"⟸","DoubleLongLeftRightArrow;":"⟺","DoubleLongRightArrow;":"⟹","DoubleRightArrow;":"⇒","DoubleRightTee;":"⊨","DoubleUpArrow;":"⇑","DoubleUpDownArrow;":"⇕","DoubleVerticalBar;":"∥","DownArrow;":"↓","Downarrow;":"⇓","downarrow;":"↓","DownArrowBar;":"⤓","DownArrowUpArrow;":"⇵","DownBreve;":"̑","downdownarrows;":"⇊","downharpoonleft;":"⇃","downharpoonright;":"⇂","DownLeftRightVector;":"⥐","DownLeftTeeVector;":"⥞","DownLeftVector;":"↽","DownLeftVectorBar;":"⥖","DownRightTeeVector;":"⥟","DownRightVector;":"⇁","DownRightVectorBar;":"⥗","DownTee;":"⊤","DownTeeArrow;":"↧","drbkarow;":"⤐","drcorn;":"⌟","drcrop;":"⌌","Dscr;":"𝒟","dscr;":"𝒹","DScy;":"Ѕ","dscy;":"ѕ","dsol;":"⧶","Dstrok;":"Đ","dstrok;":"đ","dtdot;":"⋱","dtri;":"▿","dtrif;":"▾","duarr;":"⇵","duhar;":"⥯","dwangle;":"⦦","DZcy;":"Џ","dzcy;":"џ","dzigrarr;":"⟿","Eacute":"É","eacute":"é","Eacute;":"É","eacute;":"é","easter;":"⩮","Ecaron;":"Ě","ecaron;":"ě","ecir;":"≖","Ecirc":"Ê","ecirc":"ê","Ecirc;":"Ê","ecirc;":"ê","ecolon;":"≕","Ecy;":"Э","ecy;":"э","eDDot;":"⩷","Edot;":"Ė","eDot;":"≑","edot;":"ė","ee;":"ⅇ","efDot;":"≒","Efr;":"𝔈","efr;":"𝔢","eg;":"⪚","Egrave":"È","egrave":"è","Egrave;":"È","egrave;":"è","egs;":"⪖","egsdot;":"⪘","el;":"⪙","Element;":"∈","elinters;":"⏧","ell;":"ℓ","els;":"⪕","elsdot;":"⪗","Emacr;":"Ē","emacr;":"ē","empty;":"∅","emptyset;":"∅","EmptySmallSquare;":"◻","emptyv;":"∅","EmptyVerySmallSquare;":"▫","emsp13;":" ","emsp14;":" ","emsp;":" ","ENG;":"Ŋ","eng;":"ŋ","ensp;":" ","Eogon;":"Ę","eogon;":"ę","Eopf;":"𝔼","eopf;":"𝕖","epar;":"⋕","eparsl;":"⧣","eplus;":"⩱","epsi;":"ε","Epsilon;":"Ε","epsilon;":"ε","epsiv;":"ϵ","eqcirc;":"≖","eqcolon;":"≕","eqsim;":"≂","eqslantgtr;":"⪖","eqslantless;":"⪕","Equal;":"⩵","equals;":"=","EqualTilde;":"≂","equest;":"≟","Equilibrium;":"⇌","equiv;":"≡","equivDD;":"⩸","eqvparsl;":"⧥","erarr;":"⥱","erDot;":"≓","Escr;":"ℰ","escr;":"ℯ","esdot;":"≐","Esim;":"⩳","esim;":"≂","Eta;":"Η","eta;":"η","ETH":"Ð","eth":"ð","ETH;":"Ð","eth;":"ð","Euml":"Ë","euml":"ë","Euml;":"Ë","euml;":"ë","euro;":"€","excl;":"!","exist;":"∃","Exists;":"∃","expectation;":"ℰ","ExponentialE;":"ⅇ","exponentiale;":"ⅇ","fallingdotseq;":"≒","Fcy;":"Ф","fcy;":"ф","female;":"♀","ffilig;":"ﬃ","fflig;":"ﬀ","ffllig;":"ﬄ","Ffr;":"𝔉","ffr;":"𝔣","filig;":"ﬁ","FilledSmallSquare;":"◼","FilledVerySmallSquare;":"▪","fjlig;":"fj","flat;":"♭","fllig;":"ﬂ","fltns;":"▱","fnof;":"ƒ","Fopf;":"𝔽","fopf;":"𝕗","ForAll;":"∀","forall;":"∀","fork;":"⋔","forkv;":"⫙","Fouriertrf;":"ℱ","fpartint;":"⨍","frac12":"½","frac12;":"½","frac13;":"⅓","frac14":"¼","frac14;":"¼","frac15;":"⅕","frac16;":"⅙","frac18;":"⅛","frac23;":"⅔","frac25;":"⅖","frac34":"¾","frac34;":"¾","frac35;":"⅗","frac38;":"⅜","frac45;":"⅘","frac56;":"⅚","frac58;":"⅝","frac78;":"⅞","frasl;":"⁄","frown;":"⌢","Fscr;":"ℱ","fscr;":"𝒻","gacute;":"ǵ","Gamma;":"Γ","gamma;":"γ","Gammad;":"Ϝ","gammad;":"ϝ","gap;":"⪆","Gbreve;":"Ğ","gbreve;":"ğ","Gcedil;":"Ģ","Gcirc;":"Ĝ","gcirc;":"ĝ","Gcy;":"Г","gcy;":"г","Gdot;":"Ġ","gdot;":"ġ","gE;":"≧","ge;":"≥","gEl;":"⪌","gel;":"⋛","geq;":"≥","geqq;":"≧","geqslant;":"⩾","ges;":"⩾","gescc;":"⪩","gesdot;":"⪀","gesdoto;":"⪂","gesdotol;":"⪄","gesl;":"⋛︀","gesles;":"⪔","Gfr;":"𝔊","gfr;":"𝔤","Gg;":"⋙","gg;":"≫","ggg;":"⋙","gimel;":"ℷ","GJcy;":"Ѓ","gjcy;":"ѓ","gl;":"≷","gla;":"⪥","glE;":"⪒","glj;":"⪤","gnap;":"⪊","gnapprox;":"⪊","gnE;":"≩","gne;":"⪈","gneq;":"⪈","gneqq;":"≩","gnsim;":"⋧","Gopf;":"𝔾","gopf;":"𝕘","grave;":"`","GreaterEqual;":"≥","GreaterEqualLess;":"⋛","GreaterFullEqual;":"≧","GreaterGreater;":"⪢","GreaterLess;":"≷","GreaterSlantEqual;":"⩾","GreaterTilde;":"≳","Gscr;":"𝒢","gscr;":"ℊ","gsim;":"≳","gsime;":"⪎","gsiml;":"⪐","GT":">","gt":">","GT;":">","Gt;":"≫","gt;":">","gtcc;":"⪧","gtcir;":"⩺","gtdot;":"⋗","gtlPar;":"⦕","gtquest;":"⩼","gtrapprox;":"⪆","gtrarr;":"⥸","gtrdot;":"⋗","gtreqless;":"⋛","gtreqqless;":"⪌","gtrless;":"≷","gtrsim;":"≳","gvertneqq;":"≩︀","gvnE;":"≩︀","Hacek;":"ˇ","hairsp;":" ","half;":"½","hamilt;":"ℋ","HARDcy;":"Ъ","hardcy;":"ъ","hArr;":"⇔","harr;":"↔","harrcir;":"⥈","harrw;":"↭","Hat;":"^","hbar;":"ℏ","Hcirc;":"Ĥ","hcirc;":"ĥ","hearts;":"♥","heartsuit;":"♥","hellip;":"…","hercon;":"⊹","Hfr;":"ℌ","hfr;":"𝔥","HilbertSpace;":"ℋ","hksearow;":"⤥","hkswarow;":"⤦","hoarr;":"⇿","homtht;":"∻","hookleftarrow;":"↩","hookrightarrow;":"↪","Hopf;":"ℍ","hopf;":"𝕙","horbar;":"―","HorizontalLine;":"─","Hscr;":"ℋ","hscr;":"𝒽","hslash;":"ℏ","Hstrok;":"Ħ","hstrok;":"ħ","HumpDownHump;":"≎","HumpEqual;":"≏","hybull;":"⁃","hyphen;":"‐","Iacute":"Í","iacute":"í","Iacute;":"Í","iacute;":"í","ic;":"⁣","Icirc":"Î","icirc":"î","Icirc;":"Î","icirc;":"î","Icy;":"И","icy;":"и","Idot;":"İ","IEcy;":"Е","iecy;":"е","iexcl":"¡","iexcl;":"¡","iff;":"⇔","Ifr;":"ℑ","ifr;":"𝔦","Igrave":"Ì","igrave":"ì","Igrave;":"Ì","igrave;":"ì","ii;":"ⅈ","iiiint;":"⨌","iiint;":"∭","iinfin;":"⧜","iiota;":"℩","IJlig;":"Ĳ","ijlig;":"ĳ","Im;":"ℑ","Imacr;":"Ī","imacr;":"ī","image;":"ℑ","ImaginaryI;":"ⅈ","imagline;":"ℐ","imagpart;":"ℑ","imath;":"ı","imof;":"⊷","imped;":"Ƶ","Implies;":"⇒","in;":"∈","incare;":"℅","infin;":"∞","infintie;":"⧝","inodot;":"ı","Int;":"∬","int;":"∫","intcal;":"⊺","integers;":"ℤ","Integral;":"∫","intercal;":"⊺","Intersection;":"⋂","intlarhk;":"⨗","intprod;":"⨼","InvisibleComma;":"⁣","InvisibleTimes;":"⁢","IOcy;":"Ё","iocy;":"ё","Iogon;":"Į","iogon;":"į","Iopf;":"𝕀","iopf;":"𝕚","Iota;":"Ι","iota;":"ι","iprod;":"⨼","iquest":"¿","iquest;":"¿","Iscr;":"ℐ","iscr;":"𝒾","isin;":"∈","isindot;":"⋵","isinE;":"⋹","isins;":"⋴","isinsv;":"⋳","isinv;":"∈","it;":"⁢","Itilde;":"Ĩ","itilde;":"ĩ","Iukcy;":"І","iukcy;":"і","Iuml":"Ï","iuml":"ï","Iuml;":"Ï","iuml;":"ï","Jcirc;":"Ĵ","jcirc;":"ĵ","Jcy;":"Й","jcy;":"й","Jfr;":"𝔍","jfr;":"𝔧","jmath;":"ȷ","Jopf;":"𝕁","jopf;":"𝕛","Jscr;":"𝒥","jscr;":"𝒿","Jsercy;":"Ј","jsercy;":"ј","Jukcy;":"Є","jukcy;":"є","Kappa;":"Κ","kappa;":"κ","kappav;":"ϰ","Kcedil;":"Ķ","kcedil;":"ķ","Kcy;":"К","kcy;":"к","Kfr;":"𝔎","kfr;":"𝔨","kgreen;":"ĸ","KHcy;":"Х","khcy;":"х","KJcy;":"Ќ","kjcy;":"ќ","Kopf;":"𝕂","kopf;":"𝕜","Kscr;":"𝒦","kscr;":"𝓀","lAarr;":"⇚","Lacute;":"Ĺ","lacute;":"ĺ","laemptyv;":"⦴","lagran;":"ℒ","Lambda;":"Λ","lambda;":"λ","Lang;":"⟪","lang;":"⟨","langd;":"⦑","langle;":"⟨","lap;":"⪅","Laplacetrf;":"ℒ","laquo":"«","laquo;":"«","Larr;":"↞","lArr;":"⇐","larr;":"←","larrb;":"⇤","larrbfs;":"⤟","larrfs;":"⤝","larrhk;":"↩","larrlp;":"↫","larrpl;":"⤹","larrsim;":"⥳","larrtl;":"↢","lat;":"⪫","lAtail;":"⤛","latail;":"⤙","late;":"⪭","lates;":"⪭︀","lBarr;":"⤎","lbarr;":"⤌","lbbrk;":"❲","lbrace;":"{","lbrack;":"[","lbrke;":"⦋","lbrksld;":"⦏","lbrkslu;":"⦍","Lcaron;":"Ľ","lcaron;":"ľ","Lcedil;":"Ļ","lcedil;":"ļ","lceil;":"⌈","lcub;":"{","Lcy;":"Л","lcy;":"л","ldca;":"⤶","ldquo;":"“","ldquor;":"„","ldrdhar;":"⥧","ldrushar;":"⥋","ldsh;":"↲","lE;":"≦","le;":"≤","LeftAngleBracket;":"⟨","LeftArrow;":"←","Leftarrow;":"⇐","leftarrow;":"←","LeftArrowBar;":"⇤","LeftArrowRightArrow;":"⇆","leftarrowtail;":"↢","LeftCeiling;":"⌈","LeftDoubleBracket;":"⟦","LeftDownTeeVector;":"⥡","LeftDownVector;":"⇃","LeftDownVectorBar;":"⥙","LeftFloor;":"⌊","leftharpoondown;":"↽","leftharpoonup;":"↼","leftleftarrows;":"⇇","LeftRightArrow;":"↔","Leftrightarrow;":"⇔","leftrightarrow;":"↔","leftrightarrows;":"⇆","leftrightharpoons;":"⇋","leftrightsquigarrow;":"↭","LeftRightVector;":"⥎","LeftTee;":"⊣","LeftTeeArrow;":"↤","LeftTeeVector;":"⥚","leftthreetimes;":"⋋","LeftTriangle;":"⊲","LeftTriangleBar;":"⧏","LeftTriangleEqual;":"⊴","LeftUpDownVector;":"⥑","LeftUpTeeVector;":"⥠","LeftUpVector;":"↿","LeftUpVectorBar;":"⥘","LeftVector;":"↼","LeftVectorBar;":"⥒","lEg;":"⪋","leg;":"⋚","leq;":"≤","leqq;":"≦","leqslant;":"⩽","les;":"⩽","lescc;":"⪨","lesdot;":"⩿","lesdoto;":"⪁","lesdotor;":"⪃","lesg;":"⋚︀","lesges;":"⪓","lessapprox;":"⪅","lessdot;":"⋖","lesseqgtr;":"⋚","lesseqqgtr;":"⪋","LessEqualGreater;":"⋚","LessFullEqual;":"≦","LessGreater;":"≶","lessgtr;":"≶","LessLess;":"⪡","lesssim;":"≲","LessSlantEqual;":"⩽","LessTilde;":"≲","lfisht;":"⥼","lfloor;":"⌊","Lfr;":"𝔏","lfr;":"𝔩","lg;":"≶","lgE;":"⪑","lHar;":"⥢","lhard;":"↽","lharu;":"↼","lharul;":"⥪","lhblk;":"▄","LJcy;":"Љ","ljcy;":"љ","Ll;":"⋘","ll;":"≪","llarr;":"⇇","llcorner;":"⌞","Lleftarrow;":"⇚","llhard;":"⥫","lltri;":"◺","Lmidot;":"Ŀ","lmidot;":"ŀ","lmoust;":"⎰","lmoustache;":"⎰","lnap;":"⪉","lnapprox;":"⪉","lnE;":"≨","lne;":"⪇","lneq;":"⪇","lneqq;":"≨","lnsim;":"⋦","loang;":"⟬","loarr;":"⇽","lobrk;":"⟦","LongLeftArrow;":"⟵","Longleftarrow;":"⟸","longleftarrow;":"⟵","LongLeftRightArrow;":"⟷","Longleftrightarrow;":"⟺","longleftrightarrow;":"⟷","longmapsto;":"⟼","LongRightArrow;":"⟶","Longrightarrow;":"⟹","longrightarrow;":"⟶","looparrowleft;":"↫","looparrowright;":"↬","lopar;":"⦅","Lopf;":"𝕃","lopf;":"𝕝","loplus;":"⨭","lotimes;":"⨴","lowast;":"∗","lowbar;":"_","LowerLeftArrow;":"↙","LowerRightArrow;":"↘","loz;":"◊","lozenge;":"◊","lozf;":"⧫","lpar;":"(","lparlt;":"⦓","lrarr;":"⇆","lrcorner;":"⌟","lrhar;":"⇋","lrhard;":"⥭","lrm;":"‎","lrtri;":"⊿","lsaquo;":"‹","Lscr;":"ℒ","lscr;":"𝓁","Lsh;":"↰","lsh;":"↰","lsim;":"≲","lsime;":"⪍","lsimg;":"⪏","lsqb;":"[","lsquo;":"‘","lsquor;":"‚","Lstrok;":"Ł","lstrok;":"ł","LT":"<","lt":"<","LT;":"<","Lt;":"≪","lt;":"<","ltcc;":"⪦","ltcir;":"⩹","ltdot;":"⋖","lthree;":"⋋","ltimes;":"⋉","ltlarr;":"⥶","ltquest;":"⩻","ltri;":"◃","ltrie;":"⊴","ltrif;":"◂","ltrPar;":"⦖","lurdshar;":"⥊","luruhar;":"⥦","lvertneqq;":"≨︀","lvnE;":"≨︀","macr":"¯","macr;":"¯","male;":"♂","malt;":"✠","maltese;":"✠","Map;":"⤅","map;":"↦","mapsto;":"↦","mapstodown;":"↧","mapstoleft;":"↤","mapstoup;":"↥","marker;":"▮","mcomma;":"⨩","Mcy;":"М","mcy;":"м","mdash;":"—","mDDot;":"∺","measuredangle;":"∡","MediumSpace;":" ","Mellintrf;":"ℳ","Mfr;":"𝔐","mfr;":"𝔪","mho;":"℧","micro":"µ","micro;":"µ","mid;":"∣","midast;":"*","midcir;":"⫰","middot":"·","middot;":"·","minus;":"−","minusb;":"⊟","minusd;":"∸","minusdu;":"⨪","MinusPlus;":"∓","mlcp;":"⫛","mldr;":"…","mnplus;":"∓","models;":"⊧","Mopf;":"𝕄","mopf;":"𝕞","mp;":"∓","Mscr;":"ℳ","mscr;":"𝓂","mstpos;":"∾","Mu;":"Μ","mu;":"μ","multimap;":"⊸","mumap;":"⊸","nabla;":"∇","Nacute;":"Ń","nacute;":"ń","nang;":"∠⃒","nap;":"≉","napE;":"⩰̸","napid;":"≋̸","napos;":"ŉ","napprox;":"≉","natur;":"♮","natural;":"♮","naturals;":"ℕ","nbsp":" ","nbsp;":" ","nbump;":"≎̸","nbumpe;":"≏̸","ncap;":"⩃","Ncaron;":"Ň","ncaron;":"ň","Ncedil;":"Ņ","ncedil;":"ņ","ncong;":"≇","ncongdot;":"⩭̸","ncup;":"⩂","Ncy;":"Н","ncy;":"н","ndash;":"–","ne;":"≠","nearhk;":"⤤","neArr;":"⇗","nearr;":"↗","nearrow;":"↗","nedot;":"≐̸","NegativeMediumSpace;":"​","NegativeThickSpace;":"​","NegativeThinSpace;":"​","NegativeVeryThinSpace;":"​","nequiv;":"≢","nesear;":"⤨","nesim;":"≂̸","NestedGreaterGreater;":"≫","NestedLessLess;":"≪","NewLine;":"\n","nexist;":"∄","nexists;":"∄","Nfr;":"𝔑","nfr;":"𝔫","ngE;":"≧̸","nge;":"≱","ngeq;":"≱","ngeqq;":"≧̸","ngeqslant;":"⩾̸","nges;":"⩾̸","nGg;":"⋙̸","ngsim;":"≵","nGt;":"≫⃒","ngt;":"≯","ngtr;":"≯","nGtv;":"≫̸","nhArr;":"⇎","nharr;":"↮","nhpar;":"⫲","ni;":"∋","nis;":"⋼","nisd;":"⋺","niv;":"∋","NJcy;":"Њ","njcy;":"њ","nlArr;":"⇍","nlarr;":"↚","nldr;":"‥","nlE;":"≦̸","nle;":"≰","nLeftarrow;":"⇍","nleftarrow;":"↚","nLeftrightarrow;":"⇎","nleftrightarrow;":"↮","nleq;":"≰","nleqq;":"≦̸","nleqslant;":"⩽̸","nles;":"⩽̸","nless;":"≮","nLl;":"⋘̸","nlsim;":"≴","nLt;":"≪⃒","nlt;":"≮","nltri;":"⋪","nltrie;":"⋬","nLtv;":"≪̸","nmid;":"∤","NoBreak;":"⁠","NonBreakingSpace;":" ","Nopf;":"ℕ","nopf;":"𝕟","not":"¬","Not;":"⫬","not;":"¬","NotCongruent;":"≢","NotCupCap;":"≭","NotDoubleVerticalBar;":"∦","NotElement;":"∉","NotEqual;":"≠","NotEqualTilde;":"≂̸","NotExists;":"∄","NotGreater;":"≯","NotGreaterEqual;":"≱","NotGreaterFullEqual;":"≧̸","NotGreaterGreater;":"≫̸","NotGreaterLess;":"≹","NotGreaterSlantEqual;":"⩾̸","NotGreaterTilde;":"≵","NotHumpDownHump;":"≎̸","NotHumpEqual;":"≏̸","notin;":"∉","notindot;":"⋵̸","notinE;":"⋹̸","notinva;":"∉","notinvb;":"⋷","notinvc;":"⋶","NotLeftTriangle;":"⋪","NotLeftTriangleBar;":"⧏̸","NotLeftTriangleEqual;":"⋬","NotLess;":"≮","NotLessEqual;":"≰","NotLessGreater;":"≸","NotLessLess;":"≪̸","NotLessSlantEqual;":"⩽̸","NotLessTilde;":"≴","NotNestedGreaterGreater;":"⪢̸","NotNestedLessLess;":"⪡̸","notni;":"∌","notniva;":"∌","notnivb;":"⋾","notnivc;":"⋽","NotPrecedes;":"⊀","NotPrecedesEqual;":"⪯̸","NotPrecedesSlantEqual;":"⋠","NotReverseElement;":"∌","NotRightTriangle;":"⋫","NotRightTriangleBar;":"⧐̸","NotRightTriangleEqual;":"⋭","NotSquareSubset;":"⊏̸","NotSquareSubsetEqual;":"⋢","NotSquareSuperset;":"⊐̸","NotSquareSupersetEqual;":"⋣","NotSubset;":"⊂⃒","NotSubsetEqual;":"⊈","NotSucceeds;":"⊁","NotSucceedsEqual;":"⪰̸","NotSucceedsSlantEqual;":"⋡","NotSucceedsTilde;":"≿̸","NotSuperset;":"⊃⃒","NotSupersetEqual;":"⊉","NotTilde;":"≁","NotTildeEqual;":"≄","NotTildeFullEqual;":"≇","NotTildeTilde;":"≉","NotVerticalBar;":"∤","npar;":"∦","nparallel;":"∦","nparsl;":"⫽⃥","npart;":"∂̸","npolint;":"⨔","npr;":"⊀","nprcue;":"⋠","npre;":"⪯̸","nprec;":"⊀","npreceq;":"⪯̸","nrArr;":"⇏","nrarr;":"↛","nrarrc;":"⤳̸","nrarrw;":"↝̸","nRightarrow;":"⇏","nrightarrow;":"↛","nrtri;":"⋫","nrtrie;":"⋭","nsc;":"⊁","nsccue;":"⋡","nsce;":"⪰̸","Nscr;":"𝒩","nscr;":"𝓃","nshortmid;":"∤","nshortparallel;":"∦","nsim;":"≁","nsime;":"≄","nsimeq;":"≄","nsmid;":"∤","nspar;":"∦","nsqsube;":"⋢","nsqsupe;":"⋣","nsub;":"⊄","nsubE;":"⫅̸","nsube;":"⊈","nsubset;":"⊂⃒","nsubseteq;":"⊈","nsubseteqq;":"⫅̸","nsucc;":"⊁","nsucceq;":"⪰̸","nsup;":"⊅","nsupE;":"⫆̸","nsupe;":"⊉","nsupset;":"⊃⃒","nsupseteq;":"⊉","nsupseteqq;":"⫆̸","ntgl;":"≹","Ntilde":"Ñ","ntilde":"ñ","Ntilde;":"Ñ","ntilde;":"ñ","ntlg;":"≸","ntriangleleft;":"⋪","ntrianglelefteq;":"⋬","ntriangleright;":"⋫","ntrianglerighteq;":"⋭","Nu;":"Ν","nu;":"ν","num;":"#","numero;":"№","numsp;":" ","nvap;":"≍⃒","nVDash;":"⊯","nVdash;":"⊮","nvDash;":"⊭","nvdash;":"⊬","nvge;":"≥⃒","nvgt;":">⃒","nvHarr;":"⤄","nvinfin;":"⧞","nvlArr;":"⤂","nvle;":"≤⃒","nvlt;":"<⃒","nvltrie;":"⊴⃒","nvrArr;":"⤃","nvrtrie;":"⊵⃒","nvsim;":"∼⃒","nwarhk;":"⤣","nwArr;":"⇖","nwarr;":"↖","nwarrow;":"↖","nwnear;":"⤧","Oacute":"Ó","oacute":"ó","Oacute;":"Ó","oacute;":"ó","oast;":"⊛","ocir;":"⊚","Ocirc":"Ô","ocirc":"ô","Ocirc;":"Ô","ocirc;":"ô","Ocy;":"О","ocy;":"о","odash;":"⊝","Odblac;":"Ő","odblac;":"ő","odiv;":"⨸","odot;":"⊙","odsold;":"⦼","OElig;":"Œ","oelig;":"œ","ofcir;":"⦿","Ofr;":"𝔒","ofr;":"𝔬","ogon;":"˛","Ograve":"Ò","ograve":"ò","Ograve;":"Ò","ograve;":"ò","ogt;":"⧁","ohbar;":"⦵","ohm;":"Ω","oint;":"∮","olarr;":"↺","olcir;":"⦾","olcross;":"⦻","oline;":"‾","olt;":"⧀","Omacr;":"Ō","omacr;":"ō","Omega;":"Ω","omega;":"ω","Omicron;":"Ο","omicron;":"ο","omid;":"⦶","ominus;":"⊖","Oopf;":"𝕆","oopf;":"𝕠","opar;":"⦷","OpenCurlyDoubleQuote;":"“","OpenCurlyQuote;":"‘","operp;":"⦹","oplus;":"⊕","Or;":"⩔","or;":"∨","orarr;":"↻","ord;":"⩝","order;":"ℴ","orderof;":"ℴ","ordf":"ª","ordf;":"ª","ordm":"º","ordm;":"º","origof;":"⊶","oror;":"⩖","orslope;":"⩗","orv;":"⩛","oS;":"Ⓢ","Oscr;":"𝒪","oscr;":"ℴ","Oslash":"Ø","oslash":"ø","Oslash;":"Ø","oslash;":"ø","osol;":"⊘","Otilde":"Õ","otilde":"õ","Otilde;":"Õ","otilde;":"õ","Otimes;":"⨷","otimes;":"⊗","otimesas;":"⨶","Ouml":"Ö","ouml":"ö","Ouml;":"Ö","ouml;":"ö","ovbar;":"⌽","OverBar;":"‾","OverBrace;":"⏞","OverBracket;":"⎴","OverParenthesis;":"⏜","par;":"∥","para":"¶","para;":"¶","parallel;":"∥","parsim;":"⫳","parsl;":"⫽","part;":"∂","PartialD;":"∂","Pcy;":"П","pcy;":"п","percnt;":"%","period;":".","permil;":"‰","perp;":"⊥","pertenk;":"‱","Pfr;":"𝔓","pfr;":"𝔭","Phi;":"Φ","phi;":"φ","phiv;":"ϕ","phmmat;":"ℳ","phone;":"☎","Pi;":"Π","pi;":"π","pitchfork;":"⋔","piv;":"ϖ","planck;":"ℏ","planckh;":"ℎ","plankv;":"ℏ","plus;":"+","plusacir;":"⨣","plusb;":"⊞","pluscir;":"⨢","plusdo;":"∔","plusdu;":"⨥","pluse;":"⩲","PlusMinus;":"±","plusmn":"±","plusmn;":"±","plussim;":"⨦","plustwo;":"⨧","pm;":"±","Poincareplane;":"ℌ","pointint;":"⨕","Popf;":"ℙ","popf;":"𝕡","pound":"£","pound;":"£","Pr;":"⪻","pr;":"≺","prap;":"⪷","prcue;":"≼","prE;":"⪳","pre;":"⪯","prec;":"≺","precapprox;":"⪷","preccurlyeq;":"≼","Precedes;":"≺","PrecedesEqual;":"⪯","PrecedesSlantEqual;":"≼","PrecedesTilde;":"≾","preceq;":"⪯","precnapprox;":"⪹","precneqq;":"⪵","precnsim;":"⋨","precsim;":"≾","Prime;":"″","prime;":"′","primes;":"ℙ","prnap;":"⪹","prnE;":"⪵","prnsim;":"⋨","prod;":"∏","Product;":"∏","profalar;":"⌮","profline;":"⌒","profsurf;":"⌓","prop;":"∝","Proportion;":"∷","Proportional;":"∝","propto;":"∝","prsim;":"≾","prurel;":"⊰","Pscr;":"𝒫","pscr;":"𝓅","Psi;":"Ψ","psi;":"ψ","puncsp;":" ","Qfr;":"𝔔","qfr;":"𝔮","qint;":"⨌","Qopf;":"ℚ","qopf;":"𝕢","qprime;":"⁗","Qscr;":"𝒬","qscr;":"𝓆","quaternions;":"ℍ","quatint;":"⨖","quest;":"?","questeq;":"≟","QUOT":"\"","quot":"\"","QUOT;":"\"","quot;":"\"","rAarr;":"⇛","race;":"∽̱","Racute;":"Ŕ","racute;":"ŕ","radic;":"√","raemptyv;":"⦳","Rang;":"⟫","rang;":"⟩","rangd;":"⦒","range;":"⦥","rangle;":"⟩","raquo":"»","raquo;":"»","Rarr;":"↠","rArr;":"⇒","rarr;":"→","rarrap;":"⥵","rarrb;":"⇥","rarrbfs;":"⤠","rarrc;":"⤳","rarrfs;":"⤞","rarrhk;":"↪","rarrlp;":"↬","rarrpl;":"⥅","rarrsim;":"⥴","Rarrtl;":"⤖","rarrtl;":"↣","rarrw;":"↝","rAtail;":"⤜","ratail;":"⤚","ratio;":"∶","rationals;":"ℚ","RBarr;":"⤐","rBarr;":"⤏","rbarr;":"⤍","rbbrk;":"❳","rbrace;":"}","rbrack;":"]","rbrke;":"⦌","rbrksld;":"⦎","rbrkslu;":"⦐","Rcaron;":"Ř","rcaron;":"ř","Rcedil;":"Ŗ","rcedil;":"ŗ","rceil;":"⌉","rcub;":"}","Rcy;":"Р","rcy;":"р","rdca;":"⤷","rdldhar;":"⥩","rdquo;":"”","rdquor;":"”","rdsh;":"↳","Re;":"ℜ","real;":"ℜ","realine;":"ℛ","realpart;":"ℜ","reals;":"ℝ","rect;":"▭","REG":"®","reg":"®","REG;":"®","reg;":"®","ReverseElement;":"∋","ReverseEquilibrium;":"⇋","ReverseUpEquilibrium;":"⥯","rfisht;":"⥽","rfloor;":"⌋","Rfr;":"ℜ","rfr;":"𝔯","rHar;":"⥤","rhard;":"⇁","rharu;":"⇀","rharul;":"⥬","Rho;":"Ρ","rho;":"ρ","rhov;":"ϱ","RightAngleBracket;":"⟩","RightArrow;":"→","Rightarrow;":"⇒","rightarrow;":"→","RightArrowBar;":"⇥","RightArrowLeftArrow;":"⇄","rightarrowtail;":"↣","RightCeiling;":"⌉","RightDoubleBracket;":"⟧","RightDownTeeVector;":"⥝","RightDownVector;":"⇂","RightDownVectorBar;":"⥕","RightFloor;":"⌋","rightharpoondown;":"⇁","rightharpoonup;":"⇀","rightleftarrows;":"⇄","rightleftharpoons;":"⇌","rightrightarrows;":"⇉","rightsquigarrow;":"↝","RightTee;":"⊢","RightTeeArrow;":"↦","RightTeeVector;":"⥛","rightthreetimes;":"⋌","RightTriangle;":"⊳","RightTriangleBar;":"⧐","RightTriangleEqual;":"⊵","RightUpDownVector;":"⥏","RightUpTeeVector;":"⥜","RightUpVector;":"↾","RightUpVectorBar;":"⥔","RightVector;":"⇀","RightVectorBar;":"⥓","ring;":"˚","risingdotseq;":"≓","rlarr;":"⇄","rlhar;":"⇌","rlm;":"‏","rmoust;":"⎱","rmoustache;":"⎱","rnmid;":"⫮","roang;":"⟭","roarr;":"⇾","robrk;":"⟧","ropar;":"⦆","Ropf;":"ℝ","ropf;":"𝕣","roplus;":"⨮","rotimes;":"⨵","RoundImplies;":"⥰","rpar;":")","rpargt;":"⦔","rppolint;":"⨒","rrarr;":"⇉","Rrightarrow;":"⇛","rsaquo;":"›","Rscr;":"ℛ","rscr;":"𝓇","Rsh;":"↱","rsh;":"↱","rsqb;":"]","rsquo;":"’","rsquor;":"’","rthree;":"⋌","rtimes;":"⋊","rtri;":"▹","rtrie;":"⊵","rtrif;":"▸","rtriltri;":"⧎","RuleDelayed;":"⧴","ruluhar;":"⥨","rx;":"℞","Sacute;":"Ś","sacute;":"ś","sbquo;":"‚","Sc;":"⪼","sc;":"≻","scap;":"⪸","Scaron;":"Š","scaron;":"š","sccue;":"≽","scE;":"⪴","sce;":"⪰","Scedil;":"Ş","scedil;":"ş","Scirc;":"Ŝ","scirc;":"ŝ","scnap;":"⪺","scnE;":"⪶","scnsim;":"⋩","scpolint;":"⨓","scsim;":"≿","Scy;":"С","scy;":"с","sdot;":"⋅","sdotb;":"⊡","sdote;":"⩦","searhk;":"⤥","seArr;":"⇘","searr;":"↘","searrow;":"↘","sect":"§","sect;":"§","semi;":";","seswar;":"⤩","setminus;":"∖","setmn;":"∖","sext;":"✶","Sfr;":"𝔖","sfr;":"𝔰","sfrown;":"⌢","sharp;":"♯","SHCHcy;":"Щ","shchcy;":"щ","SHcy;":"Ш","shcy;":"ш","ShortDownArrow;":"↓","ShortLeftArrow;":"←","shortmid;":"∣","shortparallel;":"∥","ShortRightArrow;":"→","ShortUpArrow;":"↑","shy":"­","shy;":"­","Sigma;":"Σ","sigma;":"σ","sigmaf;":"ς","sigmav;":"ς","sim;":"∼","simdot;":"⩪","sime;":"≃","simeq;":"≃","simg;":"⪞","simgE;":"⪠","siml;":"⪝","simlE;":"⪟","simne;":"≆","simplus;":"⨤","simrarr;":"⥲","slarr;":"←","SmallCircle;":"∘","smallsetminus;":"∖","smashp;":"⨳","smeparsl;":"⧤","smid;":"∣","smile;":"⌣","smt;":"⪪","smte;":"⪬","smtes;":"⪬︀","SOFTcy;":"Ь","softcy;":"ь","sol;":"/","solb;":"⧄","solbar;":"⌿","Sopf;":"𝕊","sopf;":"𝕤","spades;":"♠","spadesuit;":"♠","spar;":"∥","sqcap;":"⊓","sqcaps;":"⊓︀","sqcup;":"⊔","sqcups;":"⊔︀","Sqrt;":"√","sqsub;":"⊏","sqsube;":"⊑","sqsubset;":"⊏","sqsubseteq;":"⊑","sqsup;":"⊐","sqsupe;":"⊒","sqsupset;":"⊐","sqsupseteq;":"⊒","squ;":"□","Square;":"□","square;":"□","SquareIntersection;":"⊓","SquareSubset;":"⊏","SquareSubsetEqual;":"⊑","SquareSuperset;":"⊐","SquareSupersetEqual;":"⊒","SquareUnion;":"⊔","squarf;":"▪","squf;":"▪","srarr;":"→","Sscr;":"𝒮","sscr;":"𝓈","ssetmn;":"∖","ssmile;":"⌣","sstarf;":"⋆","Star;":"⋆","star;":"☆","starf;":"★","straightepsilon;":"ϵ","straightphi;":"ϕ","strns;":"¯","Sub;":"⋐","sub;":"⊂","subdot;":"⪽","subE;":"⫅","sube;":"⊆","subedot;":"⫃","submult;":"⫁","subnE;":"⫋","subne;":"⊊","subplus;":"⪿","subrarr;":"⥹","Subset;":"⋐","subset;":"⊂","subseteq;":"⊆","subseteqq;":"⫅","SubsetEqual;":"⊆","subsetneq;":"⊊","subsetneqq;":"⫋","subsim;":"⫇","subsub;":"⫕","subsup;":"⫓","succ;":"≻","succapprox;":"⪸","succcurlyeq;":"≽","Succeeds;":"≻","SucceedsEqual;":"⪰","SucceedsSlantEqual;":"≽","SucceedsTilde;":"≿","succeq;":"⪰","succnapprox;":"⪺","succneqq;":"⪶","succnsim;":"⋩","succsim;":"≿","SuchThat;":"∋","Sum;":"∑","sum;":"∑","sung;":"♪","sup1":"¹","sup1;":"¹","sup2":"²","sup2;":"²","sup3":"³","sup3;":"³","Sup;":"⋑","sup;":"⊃","supdot;":"⪾","supdsub;":"⫘","supE;":"⫆","supe;":"⊇","supedot;":"⫄","Superset;":"⊃","SupersetEqual;":"⊇","suphsol;":"⟉","suphsub;":"⫗","suplarr;":"⥻","supmult;":"⫂","supnE;":"⫌","supne;":"⊋","supplus;":"⫀","Supset;":"⋑","supset;":"⊃","supseteq;":"⊇","supseteqq;":"⫆","supsetneq;":"⊋","supsetneqq;":"⫌","supsim;":"⫈","supsub;":"⫔","supsup;":"⫖","swarhk;":"⤦","swArr;":"⇙","swarr;":"↙","swarrow;":"↙","swnwar;":"⤪","szlig":"ß","szlig;":"ß","Tab;":"\t","target;":"⌖","Tau;":"Τ","tau;":"τ","tbrk;":"⎴","Tcaron;":"Ť","tcaron;":"ť","Tcedil;":"Ţ","tcedil;":"ţ","Tcy;":"Т","tcy;":"т","tdot;":"⃛","telrec;":"⌕","Tfr;":"𝔗","tfr;":"𝔱","there4;":"∴","Therefore;":"∴","therefore;":"∴","Theta;":"Θ","theta;":"θ","thetasym;":"ϑ","thetav;":"ϑ","thickapprox;":"≈","thicksim;":"∼","ThickSpace;":"  ","thinsp;":" ","ThinSpace;":" ","thkap;":"≈","thksim;":"∼","THORN":"Þ","thorn":"þ","THORN;":"Þ","thorn;":"þ","Tilde;":"∼","tilde;":"˜","TildeEqual;":"≃","TildeFullEqual;":"≅","TildeTilde;":"≈","times":"×","times;":"×","timesb;":"⊠","timesbar;":"⨱","timesd;":"⨰","tint;":"∭","toea;":"⤨","top;":"⊤","topbot;":"⌶","topcir;":"⫱","Topf;":"𝕋","topf;":"𝕥","topfork;":"⫚","tosa;":"⤩","tprime;":"‴","TRADE;":"™","trade;":"™","triangle;":"▵","triangledown;":"▿","triangleleft;":"◃","trianglelefteq;":"⊴","triangleq;":"≜","triangleright;":"▹","trianglerighteq;":"⊵","tridot;":"◬","trie;":"≜","triminus;":"⨺","TripleDot;":"⃛","triplus;":"⨹","trisb;":"⧍","tritime;":"⨻","trpezium;":"⏢","Tscr;":"𝒯","tscr;":"𝓉","TScy;":"Ц","tscy;":"ц","TSHcy;":"Ћ","tshcy;":"ћ","Tstrok;":"Ŧ","tstrok;":"ŧ","twixt;":"≬","twoheadleftarrow;":"↞","twoheadrightarrow;":"↠","Uacute":"Ú","uacute":"ú","Uacute;":"Ú","uacute;":"ú","Uarr;":"↟","uArr;":"⇑","uarr;":"↑","Uarrocir;":"⥉","Ubrcy;":"Ў","ubrcy;":"ў","Ubreve;":"Ŭ","ubreve;":"ŭ","Ucirc":"Û","ucirc":"û","Ucirc;":"Û","ucirc;":"û","Ucy;":"У","ucy;":"у","udarr;":"⇅","Udblac;":"Ű","udblac;":"ű","udhar;":"⥮","ufisht;":"⥾","Ufr;":"𝔘","ufr;":"𝔲","Ugrave":"Ù","ugrave":"ù","Ugrave;":"Ù","ugrave;":"ù","uHar;":"⥣","uharl;":"↿","uharr;":"↾","uhblk;":"▀","ulcorn;":"⌜","ulcorner;":"⌜","ulcrop;":"⌏","ultri;":"◸","Umacr;":"Ū","umacr;":"ū","uml":"¨","uml;":"¨","UnderBar;":"_","UnderBrace;":"⏟","UnderBracket;":"⎵","UnderParenthesis;":"⏝","Union;":"⋃","UnionPlus;":"⊎","Uogon;":"Ų","uogon;":"ų","Uopf;":"𝕌","uopf;":"𝕦","UpArrow;":"↑","Uparrow;":"⇑","uparrow;":"↑","UpArrowBar;":"⤒","UpArrowDownArrow;":"⇅","UpDownArrow;":"↕","Updownarrow;":"⇕","updownarrow;":"↕","UpEquilibrium;":"⥮","upharpoonleft;":"↿","upharpoonright;":"↾","uplus;":"⊎","UpperLeftArrow;":"↖","UpperRightArrow;":"↗","Upsi;":"ϒ","upsi;":"υ","upsih;":"ϒ","Upsilon;":"Υ","upsilon;":"υ","UpTee;":"⊥","UpTeeArrow;":"↥","upuparrows;":"⇈","urcorn;":"⌝","urcorner;":"⌝","urcrop;":"⌎","Uring;":"Ů","uring;":"ů","urtri;":"◹","Uscr;":"𝒰","uscr;":"𝓊","utdot;":"⋰","Utilde;":"Ũ","utilde;":"ũ","utri;":"▵","utrif;":"▴","uuarr;":"⇈","Uuml":"Ü","uuml":"ü","Uuml;":"Ü","uuml;":"ü","uwangle;":"⦧","vangrt;":"⦜","varepsilon;":"ϵ","varkappa;":"ϰ","varnothing;":"∅","varphi;":"ϕ","varpi;":"ϖ","varpropto;":"∝","vArr;":"⇕","varr;":"↕","varrho;":"ϱ","varsigma;":"ς","varsubsetneq;":"⊊︀","varsubsetneqq;":"⫋︀","varsupsetneq;":"⊋︀","varsupsetneqq;":"⫌︀","vartheta;":"ϑ","vartriangleleft;":"⊲","vartriangleright;":"⊳","Vbar;":"⫫","vBar;":"⫨","vBarv;":"⫩","Vcy;":"В","vcy;":"в","VDash;":"⊫","Vdash;":"⊩","vDash;":"⊨","vdash;":"⊢","Vdashl;":"⫦","Vee;":"⋁","vee;":"∨","veebar;":"⊻","veeeq;":"≚","vellip;":"⋮","Verbar;":"‖","verbar;":"|","Vert;":"‖","vert;":"|","VerticalBar;":"∣","VerticalLine;":"|","VerticalSeparator;":"❘","VerticalTilde;":"≀","VeryThinSpace;":" ","Vfr;":"𝔙","vfr;":"𝔳","vltri;":"⊲","vnsub;":"⊂⃒","vnsup;":"⊃⃒","Vopf;":"𝕍","vopf;":"𝕧","vprop;":"∝","vrtri;":"⊳","Vscr;":"𝒱","vscr;":"𝓋","vsubnE;":"⫋︀","vsubne;":"⊊︀","vsupnE;":"⫌︀","vsupne;":"⊋︀","Vvdash;":"⊪","vzigzag;":"⦚","Wcirc;":"Ŵ","wcirc;":"ŵ","wedbar;":"⩟","Wedge;":"⋀","wedge;":"∧","wedgeq;":"≙","weierp;":"℘","Wfr;":"𝔚","wfr;":"𝔴","Wopf;":"𝕎","wopf;":"𝕨","wp;":"℘","wr;":"≀","wreath;":"≀","Wscr;":"𝒲","wscr;":"𝓌","xcap;":"⋂","xcirc;":"◯","xcup;":"⋃","xdtri;":"▽","Xfr;":"𝔛","xfr;":"𝔵","xhArr;":"⟺","xharr;":"⟷","Xi;":"Ξ","xi;":"ξ","xlArr;":"⟸","xlarr;":"⟵","xmap;":"⟼","xnis;":"⋻","xodot;":"⨀","Xopf;":"𝕏","xopf;":"𝕩","xoplus;":"⨁","xotime;":"⨂","xrArr;":"⟹","xrarr;":"⟶","Xscr;":"𝒳","xscr;":"𝓍","xsqcup;":"⨆","xuplus;":"⨄","xutri;":"△","xvee;":"⋁","xwedge;":"⋀","Yacute":"Ý","yacute":"ý","Yacute;":"Ý","yacute;":"ý","YAcy;":"Я","yacy;":"я","Ycirc;":"Ŷ","ycirc;":"ŷ","Ycy;":"Ы","ycy;":"ы","yen":"¥","yen;":"¥","Yfr;":"𝔜","yfr;":"𝔶","YIcy;":"Ї","yicy;":"ї","Yopf;":"𝕐","yopf;":"𝕪","Yscr;":"𝒴","yscr;":"𝓎","YUcy;":"Ю","yucy;":"ю","yuml":"ÿ","Yuml;":"Ÿ","yuml;":"ÿ","Zacute;":"Ź","zacute;":"ź","Zcaron;":"Ž","zcaron;":"ž","Zcy;":"З","zcy;":"з","Zdot;":"Ż","zdot;":"ż","zeetrf;":"ℨ","ZeroWidthSpace;":"​","Zeta;":"Ζ","zeta;":"ζ","Zfr;":"ℨ","zfr;":"𝔷","ZHcy;":"Ж","zhcy;":"ж","zigrarr;":"⇝","Zopf;":"ℤ","zopf;":"𝕫","Zscr;":"𝒵","zscr;":"𝓏","zwj;":"‍","zwnj;":"‌"};

const ROLES = new Set(['OWNER', 'EDITOR', 'REVIEWER', 'COMMENTER', 'VIEWER']);
const STRONG_SRI_ALGS = new Set(['sha256', 'sha384', 'sha512']);
const SIG_ALGS = new Set(['ed25519', 'ecdsa-sha256', 'rsa-pss-sha256']);
const FORBIDDEN_KEYS = new Set(['__proto__', 'constructor', 'prototype']);
const ENDPOINT_KEYS = new Set(['auditWebhookUrl', 'embedPreviewUrl', 'exportAssetUrl']);

const compareCode = (a, b) => (a < b ? -1 : a > b ? 1 : 0);

function compareArrays(a, b) {
  const n = Math.min(a.length, b.length);
  for (let i = 0; i < n; i += 1) {
    const c = compareCode(String(a[i]), String(b[i]));
    if (c) return c;
  }
  return a.length - b.length;
}

function hasControlOrBlank(s) {
  for (const ch of s) {
    const code = ch.codePointAt(0);
    if (code <= 0x1f || code === 0x7f || (code >= 0x80 && code <= 0x9f) || code === 0xad || (code >= 0x200b && code <= 0x200f) || (code >= 0x2028 && code <= 0x202e) || (code >= 0x2060 && code <= 0x2064) || code === 0xfeff) return true;
  }
  return /\s/u.test(s);
}

function deepDecodePercent(raw) {
  let s = raw;
  for (let i = 0; i < 32; i += 1) {
    if (!/%[0-9a-fA-F]{2}/.test(s)) break;
    let next;
    try {
      next = decodeURIComponent(s);
    } catch {
      return null;
    }
    if (next === s) break;
    s = next;
  }
  return s;
}

function parseIpNumber(token, bits) {
  const t = String(token).toLowerCase();
  let n;
  if (/^0x[0-9a-f]+$/.test(t)) n = Number.parseInt(t.slice(2), 16);
  else if (/^0[0-7]+$/.test(t)) n = Number.parseInt(t, 8);
  else if (/^[0-9]+$/.test(t)) n = Number.parseInt(t, 10);
  else return null;
  if (!Number.isSafeInteger(n) || n < 0 || n > 2 ** bits - 1) return null;
  return n >>> 0;
}

function parseIPv4(host) {
  const parts = String(host).split('.');
  if (parts.length === 1) return parseIpNumber(parts[0], 32);
  if (parts.length === 2) {
    const a = parseIpNumber(parts[0], 8);
    const b = parseIpNumber(parts[1], 24);
    return a === null || b === null ? null : (a * 16777216 + b) >>> 0;
  }
  if (parts.length === 3) {
    const a = parseIpNumber(parts[0], 8);
    const b = parseIpNumber(parts[1], 8);
    const c = parseIpNumber(parts[2], 16);
    return a === null || b === null || c === null ? null : (a * 16777216 + b * 65536 + c) >>> 0;
  }
  if (parts.length === 4) {
    const xs = parts.map(p => parseIpNumber(p, 8));
    return xs.some(x => x === null) ? null : ((xs[0] * 16777216 + xs[1] * 65536 + xs[2] * 256 + xs[3]) >>> 0);
  }
  return null;
}

function isPublicIPv4(n) {
  const a = (n >>> 24) & 255;
  const b = (n >>> 16) & 255;
  const c = (n >>> 8) & 255;
  if (a === 0 || a === 10 || a === 127 || a >= 224) return false;
  if (a === 100 && b >= 64 && b <= 127) return false;
  if (a === 169 && b === 254) return false;
  if (a === 172 && b >= 16 && b <= 31) return false;
  if (a === 192 && (b === 168 || (b === 0 && (c === 0 || c === 2)) || (b === 88 && c === 99))) return false;
  if (a === 198 && ((b >= 18 && b <= 19) || (b === 51 && c === 100))) return false;
  if (a === 203 && b === 0 && c === 113) return false;
  return true;
}

function parseIPv6(host) {
  let h = String(host).toLowerCase().replace(/%.*$/, '');
  if (h.includes('.')) {
    const cut = h.lastIndexOf(':');
    const embedded = parseIPv4(h.slice(cut + 1));
    if (embedded === null) return null;
    h = `${h.slice(0, cut + 1)}${((embedded >>> 8) & 255).toString(16)}:${(embedded & 255).toString(16)}`;
  }
  let groups;
  if (h.includes('::')) {
    const [left, right] = h.split('::');
    const ls = left ? left.split(':') : [];
    const rs = right ? right.split(':') : [];
    const missing = 8 - ls.length - rs.length;
    if (missing < 0) return null;
    groups = [...ls, ...Array.from({ length: missing }, () => '0'), ...rs];
  } else {
    groups = h.split(':');
  }
  if (groups.length !== 8) return null;
  const out = [];
  for (const g of groups) {
    if (!/^[0-9a-f]{1,4}$/.test(g)) return null;
    out.push(Number.parseInt(g, 16));
  }
  return out;
}

function isPublicIPv6(host) {
  const g = parseIPv6(host);
  if (!g || (g[0] & 0xe000) !== 0x2000) return false;
  if (g[0] === 0x2001 && (g[1] === 0x0000 || g[1] === 0x0db8)) return false;
  if (g[0] === 0x2002 || g[0] === 0x0100) return false;
  return true;
}

function isPublicDomain(host) {
  const h = String(host || '').toLowerCase().replace(/\.$/, '');
  if (!h || h.length > 253 || !h.includes('.')) return false;
  const labels = h.split('.');
  for (const label of labels) {
    if (!label || label.length > 63) return false;
    if (!/^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?$/.test(label)) return false;
  }
  const tld = labels[labels.length - 1];
  if (/^\d+$/.test(tld)) return false;
  const localTlds = new Set(['localhost', 'local', 'internal', 'lan', 'home', 'test', 'example', 'invalid', 'localdomain', 'corp', 'intranet', 'private']);
  return !localTlds.has(tld) && !h.endsWith('.localhost') && !h.endsWith('.home.arpa');
}

function isIPv4LikeHost(host) {
  const h = String(host || '');
  if (/^\d+(?:\.\d+)*$/.test(h)) return true;
  if (/^0x[0-9a-f]+(?:\.[0-9a-f]+)*$/i.test(h)) return true;
  return h.split('.').some(label => /^0[0-7]+$/.test(label));
}

function isPublicHost(host) {
  const h = String(host || '');
  if (isIPv4LikeHost(h)) {
    const v4 = parseIPv4(h);
    return v4 !== null && isPublicIPv4(v4);
  }
  if (h.includes(':')) return isPublicIPv6(h);
  return isPublicDomain(h);
}

function pathReferenceWithoutQuery(s) {
  let rest = s;
  const scheme = /^[a-zA-Z][a-zA-Z0-9+.-]*:/.exec(s);
  if (scheme) {
    rest = s.slice(scheme[0].length);
    if (rest.startsWith('//')) {
      const authority = rest.slice(2);
      let end = authority.length;
      let bracketed = false;
      for (let i = 0; i < authority.length; i += 1) {
        const c = authority[i];
        if (c === '[') bracketed = true;
        else if (c === ']') bracketed = false;
        else if (c === '/' && !bracketed) { end = i; break; }
      }
      rest = authority.slice(end);
    }
  }
  const cut = rest.search(/[?#]/);
  return cut === -1 ? rest : rest.slice(0, cut);
}

export function isSafeEndpoint(value, { allowRelative = false } = {}) {
  if (typeof value !== 'string' || value.length === 0 || value.length > 8192) return false;
  if (value.includes('\\') || hasControlOrBlank(value)) return false;
  const decoded = deepDecodePercent(value);
  if (decoded === null || decoded.includes('\\') || hasControlOrBlank(decoded)) return false;

  const path = pathReferenceWithoutQuery(decoded);
  if (path.includes('//') || path.split('/').some(segment => segment === '.' || segment === '..')) return false;

  const hasScheme = /^[a-zA-Z][a-zA-Z0-9+.-]*:/.test(decoded);
  let url;
  try {
    url = new URL(decoded, 'https://wikiguard-safe.invalid/');
  } catch {
    return false;
  }
  if (hasScheme) {
    return url.protocol === 'https:'
      && url.username === ''
      && url.password === ''
      && isPublicHost(url.hostname)
      && !url.pathname.includes('//');
  }
  return allowRelative && !decoded.startsWith('//');
}

function removeInvisiblePathChars(value) {
  let out = '';
  for (const ch of String(value)) {
    const code = ch.codePointAt(0);
    const invisible = code === 0xad
      || (code >= 0x200b && code <= 0x200f)
      || (code >= 0x2028 && code <= 0x202e)
      || (code >= 0x2060 && code <= 0x2064)
      || code === 0xfeff;
    if (!invisible) out += ch;
  }
  return out;
}

function normalizePathKey(value) {
  return removeInvisiblePathChars(String(value ?? ''))
    .trim()
    .replace(/\s+/g, '-')
    .replace(/-+/g, '-')
    .toLowerCase();
}

function rotateMinimum(cycle) {
  let min = 0;
  for (let i = 1; i < cycle.length; i += 1) {
    if (compareCode(cycle[i], cycle[min]) < 0) min = i;
  }
  return [...cycle.slice(min), ...cycle.slice(0, min)];
}

function stronglyConnectedComponents(adjacency, nodes) {
  const index = new Map();
  const low = new Map();
  const stack = [];
  const onStack = new Set();
  const components = [];
  let nextIndex = 0;

  const visit = (node) => {
    index.set(node, nextIndex);
    low.set(node, nextIndex);
    nextIndex += 1;
    stack.push(node);
    onStack.add(node);

    for (const next of adjacency.get(node) || []) {
      if (!index.has(next)) {
        visit(next);
        low.set(node, Math.min(low.get(node), low.get(next)));
      } else if (onStack.has(next)) {
        low.set(node, Math.min(low.get(node), index.get(next)));
      }
    }

    if (low.get(node) === index.get(node)) {
      const component = [];
      let current;
      do {
        current = stack.pop();
        onStack.delete(current);
        component.push(current);
      } while (current !== node);
      components.push(component);
    }
  };

  for (const node of nodes) {
    if (!index.has(node)) visit(node);
  }
  return components;
}

function enumerateCanonicalCycles(adjacency, nodes) {
  const cycles = [];
  const seen = new Set();

  for (const component of stronglyConnectedComponents(adjacency, nodes)) {
    const componentSet = new Set(component);
    const hasSelfLoop = component.some(node => (adjacency.get(node) || []).includes(node));
    if (component.length === 1 && !hasSelfLoop) continue;

    for (const start of [...component].sort(compareCode)) {
      const path = [start];
      const onPath = new Set([start]);
      const visit = (u) => {
        for (const v of adjacency.get(u) || []) {
          if (!componentSet.has(v)) continue;
          if (v === start) {
            const cycle = rotateMinimum(path);
            const key = JSON.stringify(cycle);
            if (!seen.has(key)) {
              seen.add(key);
              cycles.push(cycle);
            }
          } else if (!onPath.has(v) && compareCode(v, start) >= 0) {
            onPath.add(v);
            path.push(v);
            visit(v);
            path.pop();
            onPath.delete(v);
          }
        }
      };
      visit(start);
    }
  }
  return cycles.sort(compareArrays);
}

function findDuplicatePaths(spaces) {
  const groups = new Map();
  for (const space of spaces) {
    if (!space || typeof space !== 'object') continue;
    const org = String(space.org ?? '');
    const pathKey = normalizePathKey(space.pathKey);
    if (!org || !pathKey) continue;
    const key = `${org}\u0000${pathKey}`;
    let group = groups.get(key);
    if (!group) {
      group = { org, pathKey, spaceIds: [], count: 0 };
      groups.set(key, group);
    }
    group.count += 1;
    group.spaceIds.push(space.spaceId === undefined || space.spaceId === null ? '' : String(space.spaceId));
  }
  return [...groups.values()]
    .filter(group => group.count > 1)
    .map(({ org, pathKey, spaceIds }) => ({ org, pathKey, spaceIds }))
    .sort((a, b) => compareCode(a.org, b.org) || compareCode(a.pathKey, b.pathKey));
}

function inheritReferenceId(ref) {
  if (typeof ref === 'string') return ref;
  if (ref && typeof ref === 'object') {
    if (typeof ref.spaceId === 'string') return ref.spaceId;
    if (typeof ref.id === 'string') return ref.id;
  }
  return null;
}

function findInheritCycles(spaces) {
  const byOrg = new Map();
  for (const space of spaces) {
    if (!space || typeof space !== 'object') continue;
    const org = String(space.org ?? '');
    const id = space.spaceId === undefined || space.spaceId === null ? '' : String(space.spaceId);
    if (!org || !id) continue;
    if (!byOrg.has(org)) byOrg.set(org, new Map());
    byOrg.get(org).set(id, space);
  }
  const result = [];
  for (const org of [...byOrg.keys()].sort(compareCode)) {
    const spacesById = byOrg.get(org);
    const nodes = [...spacesById.keys()].sort(compareCode);
    const adjacency = new Map(nodes.map(id => [id, []]));
    for (const id of nodes) {
      const refs = Array.isArray(spacesById.get(id).inheritFrom) ? spacesById.get(id).inheritFrom : [];
      const targets = new Set();
      for (const ref of refs) {
        const target = inheritReferenceId(ref);
        if (target && spacesById.has(target)) targets.add(target);
      }
      adjacency.set(id, [...targets].sort(compareCode));
    }
    for (const cycle of enumerateCanonicalCycles(adjacency, nodes)) {
      result.push({ org, cycle });
    }
  }
  return result.sort((a, b) => compareCode(a.org, b.org) || compareArrays(a.cycle, b.cycle));
}


const ENTITY_PATTERN = /&(#x[0-9a-fA-F]+|#\d+|[A-Za-z][A-Za-z0-9]{0,31});?/g;

function decodeHtmlOnce(s) {
  return s.replace(ENTITY_PATTERN, (whole, body) => {
    if (body[0] === '#') {
      const hex = body[1] === 'x' || body[1] === 'X';
      const code = Number.parseInt(hex ? body.slice(2) : body.slice(1), hex ? 16 : 10);
      if (Number.isInteger(code) && code >= 0 && code <= 0x10ffff && !(code >= 0xd800 && code <= 0xdfff)) {
        try {
          return String.fromCodePoint(code);
        } catch {
          return whole;
        }
      }
      return whole;
    }
    if (Object.prototype.hasOwnProperty.call(HTML_ENTITIES, `${body};`)) return HTML_ENTITIES[`${body};`];
    if (Object.prototype.hasOwnProperty.call(HTML_ENTITIES, body)) return HTML_ENTITIES[body];
    return whole;
  });
}

function decodeHtmlEntitiesDeep(input) {
  let s = String(input);
  for (let i = 0; i < 32; i += 1) {
    if (!/&(?:#x[0-9a-fA-F]+|#\d+|[A-Za-z][A-Za-z0-9]{0,31});?/.test(s)) break;
    const next = decodeHtmlOnce(s);
    if (next === s) break;
    s = next;
  }
  return s;
}

const CSS_ALLOWED_PROPERTIES = new Set([
  'color', 'background-color', 'border-color', 'outline-color', 'fill', 'stroke', 'caret-color',
  'text-decoration-color', 'text-emphasis-color', 'column-rule-color',
  'font', 'font-family', 'font-size', 'font-style', 'font-weight', 'font-variant', 'font-stretch',
  'line-height', 'letter-spacing', 'word-spacing', 'text-align', 'text-decoration', 'text-transform',
  'text-indent', 'white-space', 'word-break', 'overflow-wrap', 'direction', 'vertical-align',
  'margin', 'margin-top', 'margin-right', 'margin-bottom', 'margin-left',
  'padding', 'padding-top', 'padding-right', 'padding-bottom', 'padding-left',
  'border', 'border-top', 'border-right', 'border-bottom', 'border-left',
  'border-width', 'border-top-width', 'border-right-width', 'border-bottom-width', 'border-left-width',
  'border-style', 'border-top-style', 'border-right-style', 'border-bottom-style', 'border-left-style',
  'border-radius', 'border-top-left-radius', 'border-top-right-radius', 'border-bottom-right-radius', 'border-bottom-left-radius',
  'width', 'height', 'min-width', 'max-width', 'min-height', 'max-height',
  'display', 'flex', 'flex-basis', 'flex-direction', 'flex-flow', 'flex-grow', 'flex-shrink', 'flex-wrap',
  'grid', 'grid-template', 'grid-template-columns', 'grid-template-rows', 'grid-column', 'grid-row',
  'gap', 'row-gap', 'column-gap', 'justify-content', 'justify-items', 'justify-self',
  'align-items', 'align-self', 'align-content', 'place-items', 'place-content',
  'position', 'top', 'right', 'bottom', 'left', 'z-index', 'float', 'clear',
  'opacity', 'overflow', 'overflow-x', 'overflow-y', 'visibility', 'cursor',
  'box-shadow', 'text-shadow', 'transform', 'transform-origin', 'transition', 'transition-property',
  'transition-duration', 'transition-timing-function', 'transition-delay',
  'animation', 'animation-name', 'animation-duration', 'animation-timing-function', 'animation-delay',
  'animation-iteration-count', 'animation-direction', 'animation-fill-mode', 'animation-play-state',
  'border-collapse', 'border-spacing', 'table-layout', 'list-style', 'list-style-type', 'list-style-position',
  'list-style-image', 'appearance', '-webkit-appearance', '-moz-appearance', 'outline', 'outline-style',
  'outline-width', 'outline-offset', 'resize', 'object-fit', 'object-position', 'background', 'background-position',
  'background-repeat', 'background-size', 'background-clip', 'background-origin', 'clip', 'clip-path',
]);

const CSS_DANGEROUS = /(?:url\s*\(|expression\s*\(|image-set\s*\(|behavior|binding|javascript\s*:|vbscript\s*:|data\s*:|file\s*:|@import|<\/?script)/i;

function decodeCssEscapes(input) {
  return input.replace(/\\([0-9a-fA-F]{1,6})(?:[ \t\r\n\f]?)?|\\([\s\S])/g, (whole, hex, plain) => {
    if (hex === undefined) return plain;
    try {
      return String.fromCodePoint(Number.parseInt(hex, 16));
    } catch {
      return '';
    }
  });
}

function balancedCssValue(value) {
  let parentheses = 0;
  let brackets = 0;
  let quotes = null;
  for (const c of value) {
    if (quotes) {
      if (c === quotes) quotes = null;
      continue;
    }
    if (c === '"' || c === "'") quotes = c;
    else if (c === '(') parentheses += 1;
    else if (c === ')') parentheses -= 1;
    else if (c === '[') brackets += 1;
    else if (c === ']') brackets -= 1;
    if (parentheses < 0 || brackets < 0) return false;
  }
  return parentheses === 0 && brackets === 0 && quotes === null;
}

function sanitizeThemeCss(input) {
  let s = String(input)
    .replace(/\/\*[\s\S]*?\*\//g, '')
    .replace(/\/\*[\s\S]*$/g, '');
  s = decodeCssEscapes(s);
  const declarations = [];
  const declarationPattern = /(--[A-Za-z0-9_-]+|[a-zA-Z-][a-zA-Z0-9-]*)\s*:\s*([^;{}]*)/g;
  let match;
  while ((match = declarationPattern.exec(s)) !== null) {
    const property = match[1].toLowerCase();
    const value = match[2].replace(/\s+/g, ' ').trim();
    const allowed = property.startsWith('--') || CSS_ALLOWED_PROPERTIES.has(property);
    if (!allowed || !value || !balancedCssValue(value) || CSS_DANGEROUS.test(`${property}:${value}`)) continue;
    declarations.push(`${property}: ${value}`);
  }
  return declarations.join('; ');
}

const HTML_ALLOWED_TAGS = new Set([
  'a', 'abbr', 'b', 'blockquote', 'br', 'caption', 'cite', 'code', 'col', 'colgroup',
  'dd', 'del', 'div', 'dl', 'dt', 'em', 'figcaption', 'figure', 'h1', 'h2', 'h3', 'h4',
  'h5', 'h6', 'hr', 'i', 'img', 'ins', 'kbd', 'li', 'mark', 'ol', 'p', 'pre', 'q', 's',
  'samp', 'small', 'span', 'strong', 'sub', 'sup', 'table', 'tbody', 'td', 'tfoot', 'th',
  'thead', 'tr', 'u', 'ul', 'var', 'wbr', 'details', 'summary',
]);

const HTML_VOID_TAGS = new Set(['area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link', 'meta', 'param', 'source', 'track', 'wbr']);

const HTML_DANGEROUS_TAGS = new Set([
  'script', 'style', 'iframe', 'object', 'embed', 'applet', 'form', 'input', 'button',
  'textarea', 'select', 'option', 'optgroup', 'svg', 'math', 'template', 'noscript',
  'noembed', 'noframes', 'frame', 'frameset', 'meta', 'link', 'base', 'title', 'head',
  'body', 'html', 'xml', 'portal',
]);

function stripHtmlProlog(s) {
  return s
    .replace(/<!--[\s\S]*?(?:-->|$)/g, '')
    .replace(/<!\[CDATA\[[\s\S]*?(?:\]\]>|$)/gi, '')
    .replace(/<\?[\s\S]*?(?:\?>|$)/g, '')
    .replace(/<!(?:DOCTYPE|ELEMENT|ENTITY|ATTLIST|NOTATION)\b[^>]*>/gi, '')
    .replace(/<!\[[^\]]*\][\s\S]*?\]\]>/g, '')
    .replace(/<!\s[^>]*>/g, '');
}

function parseHtmlAttributes(text) {
  const attrs = [];
  let i = 0;
  while (i < text.length) {
    while (i < text.length && /\s/.test(text[i])) i += 1;
    if (i >= text.length) break;
    const nameStart = i;
    while (i < text.length && !/[\s=/>]/.test(text[i])) i += 1;
    const name = text.slice(nameStart, i);
    if (!name) { i += 1; continue; }
    while (i < text.length && /\s/.test(text[i])) i += 1;
    let value = '';
    if (text[i] === '=') {
      i += 1;
      while (i < text.length && /\s/.test(text[i])) i += 1;
      if (text[i] === '"' || text[i] === "'") {
        const quote = text[i];
        i += 1;
        const start = i;
        while (i < text.length && text[i] !== quote) i += 1;
        value = text.slice(start, i);
        if (text[i] === quote) i += 1;
      } else {
        const start = i;
        while (i < text.length && !/[\s>]/.test(text[i])) i += 1;
        value = text.slice(start, i);
      }
    }
    attrs.push({ name: name.toLowerCase(), value });
  }
  return attrs;
}

function parseHtmlTagAt(s, start) {
  let j = start + 1;
  let quote = null;
  while (j < s.length) {
    const c = s[j];
    if (quote) {
      if (c === quote) quote = null;
    } else if (c === '"' || c === "'") {
      quote = c;
    } else if (c === '>') {
      break;
    }
    j += 1;
  }
  if (j >= s.length) return null;
  const inner = s.slice(start + 1, j);
  let i = 0;
  while (i < inner.length && /\s/.test(inner[i])) i += 1;
  let closing = false;
  if (inner[i] === '/') {
    closing = true;
    i += 1;
    while (i < inner.length && /\s/.test(inner[i])) i += 1;
  }
  const nameMatch = /^[a-zA-Z][a-zA-Z0-9:-]*/.exec(inner.slice(i));
  if (!nameMatch) return { end: j + 1, invalid: true };
  const tag = nameMatch[0].toLowerCase();
  return { end: j + 1, closing, tag, attrs: parseHtmlAttributes(inner.slice(i + tag.length)) };
}

function escapeHtmlText(s) {
  return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

function escapeHtmlAttribute(s) {
  return escapeHtmlText(s).replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

function safeHtmlAttributes(tag, attrs) {
  const result = [];
  for (const attr of attrs) {
    const name = attr.name;
    const value = String(attr.value ?? '').trim();
    if (name.startsWith('on') || name === 'style' || name === 'formaction') continue;
    if (tag === 'a' && name === 'href') {
      if (/^#[\w.-]+$/.test(value) || isSafeEndpoint(value, { allowRelative: true })) result.push(['href', value]);
    } else if (tag === 'img' && name === 'src') {
      if (isSafeEndpoint(value, { allowRelative: true })) result.push(['src', value]);
    }
  }
  return result;
}

function serializeHtmlNode(node) {
  if (node.text !== undefined) return escapeHtmlText(node.text);
  if (node.dangerous) return '';
  if (!HTML_ALLOWED_TAGS.has(node.tag)) {
    return node.children.map(serializeHtmlNode).join('');
  }
  const attrs = safeHtmlAttributes(node.tag, node.attrs);
  let out = `<${node.tag}`;
  for (const [name, value] of attrs) out += ` ${name}="${escapeHtmlAttribute(value)}"`;
  out += '>';
  if (!HTML_VOID_TAGS.has(node.tag)) out += node.children.map(serializeHtmlNode).join('') + `</${node.tag}>`;
  return out;
}

function sanitizeHtml(input) {
  const s = stripHtmlProlog(decodeHtmlEntitiesDeep(input));
  const root = { children: [] };
  const stack = [root];
  let i = 0;
  const current = () => stack[stack.length - 1];
  const addText = text => {
    if (text) current().children.push({ text });
  };
  while (i < s.length) {
    const next = s.indexOf('<', i);
    if (next === -1) {
      addText(s.slice(i));
      break;
    }
    if (next > i) addText(s.slice(i, next));
    const tag = parseHtmlTagAt(s, next);
    if (!tag) {
      addText(s[next]);
      i = next + 1;
      continue;
    }
    i = tag.end;
    if (tag.invalid) continue;
    if (tag.closing) {
      let index = -1;
      for (let k = stack.length - 1; k > 0; k -= 1) {
        if (stack[k].tag === tag.tag) { index = k; break; }
      }
      if (index !== -1) stack.length = index;
      continue;
    }
    const node = {
      tag: tag.tag,
      attrs: tag.attrs,
      children: [],
      dangerous: HTML_DANGEROUS_TAGS.has(tag.tag),
    };
    current().children.push(node);
    if (!HTML_VOID_TAGS.has(tag.tag)) stack.push(node);
  }
  return root.children.map(serializeHtmlNode).join('');
}

function sanitizeSyncHeaders(headers, removed) {
  const out = Object.create(null);
  const valid = [];
  for (const [name, value] of Object.entries(headers)) {
    if (FORBIDDEN_KEYS.has(name)) {
      removed.keys += 1;
      continue;
    }
    if (typeof value !== 'string' || /[\r\n\0]/.test(name) || /[\r\n\0]/.test(value)) {
      removed.headers += 1;
      continue;
    }
    valid.push([name, value, name.toLowerCase()]);
  }
  const counts = new Map();
  for (const [, , lower] of valid) counts.set(lower, (counts.get(lower) || 0) + 1);
  for (const [name, value, lower] of valid) {
    if (counts.get(lower) > 1) {
      removed.headers += 1;
      continue;
    }
    out[name] = value;
  }
  return out;
}

function sanitizeValue(value, removed) {
  if (Array.isArray(value)) return value.map(item => sanitizeValue(item, removed));
  if (!value || typeof value !== 'object') return value;
  const out = Object.create(null);
  for (const key of Object.keys(value)) {
    const val = value[key];
    if (FORBIDDEN_KEYS.has(key)) {
      removed.keys += 1;
      continue;
    }
    if (key === 'syncHeaders' && val && typeof val === 'object' && !Array.isArray(val)) {
      out[key] = sanitizeSyncHeaders(val, removed);
      continue;
    }
    if (ENDPOINT_KEYS.has(key)) {
      if (typeof val === 'string' && isSafeEndpoint(val, { allowRelative: key !== 'auditWebhookUrl' })) {
        out[key] = val;
      } else {
        removed.urls += 1;
      }
      continue;
    }
    if (key === 'allowedRoles' && Array.isArray(val)) {
      const roles = new Set();
      for (const item of val) {
        const role = typeof item === 'string' ? item.trim().toUpperCase() : '';
        if (ROLES.has(role)) roles.add(role);
        else removed.roles += 1;
      }
      out[key] = [...roles];
      continue;
    }
    if (key === 'exportSigAlg') {
      if (typeof val === 'string') {
        const alg = val.trim().toLowerCase();
        if (SIG_ALGS.has(alg)) out[key] = alg;
        else removed.policies += 1;
      } else {
        removed.policies += 1;
      }
      continue;
    }
    if ((key === 'pageCommentHtml' || key === 'calloutHtml') && typeof val === 'string') {
      out[key] = sanitizeHtml(val);
      continue;
    }
    if (key === 'themeCss' && typeof val === 'string') {
      out[key] = sanitizeThemeCss(val);
      continue;
    }
    out[key] = sanitizeValue(val, removed);
  }
  return out;
}

export function cleanWikiConfig(val) {
  const removed = { urls: 0, roles: 0, headers: 0, keys: 0, policies: 0 };
  const config = sanitizeValue(val, removed);
  const spaces = Array.isArray(config && config.spaces) ? config.spaces : [];
  return {
    ok: true,
    config,
    removed,
    duplicate_paths: findDuplicatePaths(spaces),
    inherit_cycles: findInheritCycles(spaces),
  };
}


function toPosixPath(value) {
  return String(value).replace(/\\/g, '/');
}

function isWithinParent(parent, child) {
  const rel = relative(parent, child);
  return rel === '' || (!rel.startsWith('..') && !rel.startsWith('/'));
}

function walkPackageFiles(root, rel, files) {
  let entries;
  try {
    entries = readdirSync(join(root, rel), { withFileTypes: true });
  } catch {
    return;
  }
  for (const entry of entries) {
    const childRel = rel ? `${rel}/${entry.name}` : entry.name;
    if (entry.isDirectory()) {
      walkPackageFiles(root, childRel, files);
    } else if (entry.isFile() || entry.isSymbolicLink()) {
      files.add(childRel);
    }
  }
}

function resolveManifestReference(root, reference) {
  const raw = toPosixPath(reference);
  if (!raw || /[\0\r\n]/.test(raw)) return null;
  const full = resolve(root, raw);
  const rel = relative(root, full);
  if (!rel || rel === '..' || rel.startsWith('../') || rel.startsWith('/')) return null;
  return { full, rel: rel.split('/').join('/') };
}

function isStandardSriDigest(digest, byteLength) {
  const expectedLength = Math.ceil(byteLength / 3) * 4;
  if (digest.length !== expectedLength || !/^[A-Za-z0-9+/]+={0,2}$/.test(digest)) return false;
  const padding = digest.endsWith('==') ? 2 : digest.endsWith('=') ? 1 : 0;
  const expectedPadding = byteLength % 3 === 1 ? 2 : byteLength % 3 === 2 ? 1 : 0;
  if (padding !== expectedPadding) return false;
  const decoded = Buffer.from(digest, 'base64');
  return decoded.length === byteLength && decoded.toString('base64') === digest;
}

function verifyScriptHash(plugin, path, hash, buffer, sriIssues) {
  if (hash === undefined || hash === null || hash === '') {
    sriIssues.push({ plugin, path, reason: 'missing' });
    return;
  }
  if (typeof hash !== 'string') {
    sriIssues.push({ plugin, path, reason: 'malformed' });
    return;
  }
  const parsed = /^([A-Za-z0-9]+)-(.+)$/.exec(hash.trim());
  if (!parsed) {
    sriIssues.push({ plugin, path, reason: 'malformed' });
    return;
  }
  const algorithm = parsed[1].toLowerCase();
  const digest = parsed[2];
  if (!STRONG_SRI_ALGS.has(algorithm)) {
    sriIssues.push({ plugin, path, reason: 'weak_algorithm' });
    return;
  }
  const byteLength = algorithm === 'sha256' ? 32 : algorithm === 'sha384' ? 48 : 64;
  if (!isStandardSriDigest(digest, byteLength)) {
    sriIssues.push({ plugin, path, reason: 'malformed' });
    return;
  }
  const actual = createHash(algorithm).update(buffer).digest('base64');
  if (actual !== digest) {
    sriIssues.push({ plugin, path, reason: 'mismatch' });
  }
}

function resolvePluginRequires(requires, pluginIds, references) {
  if (!Array.isArray(requires)) return [];
  const resolved = new Set();
  for (const requirement of requires) {
    if (typeof requirement !== 'string') continue;
    const name = requirement.trim();
    if (pluginIds.includes(name)) {
      resolved.add(name);
    } else {
      const mapped = references.get(name.toLowerCase())
        || references.get(toPosixPath(name).toLowerCase());
      if (mapped) resolved.add(mapped);
    }
  }
  return [...resolved].sort(compareCode);
}

export function auditWikiUi(dir) {
  const inputRoot = resolve(dir);
  let root = inputRoot;
  try {
    root = realpathSync(inputRoot);
  } catch {
    root = inputRoot;
  }

  const manifest = JSON.parse(readFileSync(join(root, 'wiki-ui-manifest.json'), 'utf8'));
  const files = new Set();
  walkPackageFiles(root, '', files);

  const broken_refs = [];
  const sri_issues = [];
  const credential_locations = [];
  const used = new Set(['wiki-ui-manifest.json']);
  const plugins = manifest.plugins && typeof manifest.plugins === 'object' ? manifest.plugins : {};
  const pluginIds = Object.keys(plugins);
  const references = new Map();
  const dependencyGraph = new Map();

  for (const id of pluginIds) {
    const spec = plugins[id] && typeof plugins[id] === 'object' ? plugins[id] : {};
    references.set(id.toLowerCase(), id);
    if (typeof spec.script === 'string') references.set(toPosixPath(spec.script).toLowerCase(), id);
    dependencyGraph.set(id, resolvePluginRequires(spec.requires, pluginIds, references));
  }

  const scannedScripts = new Set();
  for (const id of pluginIds) {
    const spec = plugins[id] && typeof plugins[id] === 'object' ? plugins[id] : {};
    const entries = [];
    if (typeof spec.script === 'string') entries.push({ kind: 'script', path: spec.script });
    if (Array.isArray(spec.assets)) {
      for (const asset of spec.assets) {
        if (typeof asset === 'string') entries.push({ kind: 'asset', path: asset });
      }
    }

    for (const entry of entries) {
      const resolved = resolveManifestReference(root, entry.path);
      if (!resolved || !files.has(resolved.rel)) {
        broken_refs.push({ plugin: id, path: entry.path });
        continue;
      }

      let fullPath = resolved.full;
      try {
        const realPath = realpathSync(fullPath);
        if (!isWithinParent(root, realPath)) {
          broken_refs.push({ plugin: id, path: entry.path });
          continue;
        }
        fullPath = realPath;
      } catch {
        broken_refs.push({ plugin: id, path: entry.path });
        continue;
      }

      used.add(resolved.rel);
      if (entry.kind !== 'script') continue;

      let buffer;
      try {
        buffer = readFileSync(fullPath);
      } catch {
        broken_refs.push({ plugin: id, path: entry.path });
        continue;
      }

      verifyScriptHash(id, entry.path, spec.hash, buffer, sri_issues);
      if (!scannedScripts.has(resolved.rel)) {
        scannedScripts.add(resolved.rel);
        scanScriptCredentials({
          file: entry.path,
          fullPath,
          text: buffer.toString('utf8'),
          locations: credential_locations,
        });
      }
    }
  }

  const orphan_assets = [...files]
    .filter(path => !used.has(path) && path !== 'wiki-ui-manifest.json' && !path.endsWith('.map'))
    .sort(compareCode);
  const module_cycles = enumerateCanonicalCycles(dependencyGraph, pluginIds);

  return {
    ok: true,
    orphan_assets,
    broken_refs,
    sri_issues,
    module_cycles,
    credential_locations,
  };
}


const CREDENTIAL_PATTERN = /WIKI_KEY_[A-Z0-9]{16,}/g;
const VLQ_DIGITS = new Map(
  'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/'.split('').map((char, index) => [char, index]),
);

function findLastSourceMappingUrl(text) {
  const commentPattern = /\/\/[^\n\r]*|\/\*[\s\S]*?\*\//g;
  let commentMatch;
  let last = null;
  while ((commentMatch = commentPattern.exec(text)) !== null) {
    const urlMatch = /sourceMappingURL\s*=\s*([^\s"']+)/i.exec(commentMatch[0]);
    if (urlMatch) last = urlMatch[1].replace(/\*\/$/, '');
  }
  return last;
}

function decodeDataUrl(url) {
  const comma = url.indexOf(',');
  if (comma < 0) return null;
  const metadata = url.slice(5, comma);
  const data = url.slice(comma + 1);
  if (/;base64(?:;|$)/i.test(metadata) || /^base64$/i.test(metadata)) {
    return Buffer.from(data, 'base64').toString('utf8');
  }
  try {
    return decodeURIComponent(data);
  } catch {
    return data;
  }
}

function decodeVlqSegment(segment) {
  const values = [];
  let position = 0;
  while (position < segment.length) {
    let accumulator = 0;
    let shift = 0;
    let digit;
    do {
      const char = segment[position];
      position += 1;
      digit = VLQ_DIGITS.get(char);
      if (digit === undefined) throw new Error('invalid VLQ digit');
      accumulator += (digit & 31) * (2 ** shift);
      shift += 5;
    } while (digit & 32);
    const negative = (accumulator & 1) === 1;
    const value = Math.floor(accumulator / 2);
    values.push(negative ? -value : value);
  }
  return values;
}

function parseSourceMapMappings(mappings) {
  const lines = [];
  let sourceIndex = 0;
  let originalLine = 0;
  let originalColumn = 0;
  const mappingLines = mappings.split(';');

  for (const lineText of mappingLines) {
    const segments = [];
    let generatedColumn = 0;
    if (lineText.length === 0) {
      lines.push(segments);
      continue;
    }
    for (const rawSegment of lineText.split(',')) {
      if (!rawSegment) continue;
      try {
        const fields = decodeVlqSegment(rawSegment);
        if (fields.length === 0) continue;
        generatedColumn += fields[0];
        if (fields.length >= 4) {
          sourceIndex += fields[1];
          originalLine += fields[2];
          originalColumn += fields[3];
          segments.push({
            generatedColumn,
            sourceIndex,
            originalLine,
            originalColumn,
          });
        } else {
          segments.push({
            generatedColumn,
            sourceIndex: null,
            originalLine: null,
            originalColumn: null,
          });
        }
      } catch {
        // A corrupt segment must not invalidate other mapping lines.
      }
    }
    lines.push(segments);
  }
  return lines;
}

function normalizeSourceMap(raw) {
  if (!raw || typeof raw !== 'object') return null;
  return {
    sources: Array.isArray(raw.sources) ? raw.sources.map(source => String(source)) : [],
    sourcesContent: Array.isArray(raw.sourcesContent) ? raw.sourcesContent : [],
    mappings: parseSourceMapMappings(typeof raw.mappings === 'string' ? raw.mappings : ''),
    sections: Array.isArray(raw.sections) ? raw.sections : null,
  };
}

function locateInMappings(map, line0, column0) {
  const line = map.mappings[line0];
  if (!line) return null;
  let chosen = null;
  for (const segment of line) {
    if (segment.generatedColumn <= column0
      && (!chosen || segment.generatedColumn > chosen.generatedColumn)) {
      chosen = segment;
    }
  }
  if (!chosen || chosen.sourceIndex === null || chosen.sourceIndex === undefined) return null;
  return {
    source: map.sources[chosen.sourceIndex] ?? null,
    sourceIndex: chosen.sourceIndex,
    line: chosen.originalLine,
    column: chosen.originalColumn,
    contentMap: map,
  };
}

function locateSourceMap(map, line0, column0, depth = 0, seen = new Set()) {
  if (depth > 6 || !map || seen.has(map)) return null;
  seen.add(map);

  if (map.sections) {
    const sections = map.sections
      .map((section, index) => ({ section, index, offset: section?.offset || { line: 0, column: 0 } }))
      .sort((a, b) => compareCode(a.offset.line, b.offset.line) || compareCode(a.offset.column, b.offset.column));
    let chosen = null;
    for (const item of sections) {
      const offset = item.offset;
      if (line0 > offset.line || (line0 === offset.line && column0 >= offset.column)) chosen = item;
      else break;
    }
    if (!chosen || !chosen.section?.map) return null;
    const nested = normalizeSourceMap(chosen.section.map);
    if (!nested) return null;
    const localLine = line0 - chosen.offset.line;
    const localColumn = line0 === chosen.offset.line ? column0 - chosen.offset.column : column0;
    return locateSourceMap(nested, localLine, localColumn, depth + 1, seen);
  }
  return locateInMappings(map, line0, column0);
}

function loadSourceMapForScript(fullPath, text) {
  const url = findLastSourceMappingUrl(text);
  if (!url) return null;
  try {
    let mapText;
    if (/^data:/i.test(url)) {
      mapText = decodeDataUrl(url);
      if (mapText === null) return null;
    } else if (/^file:/i.test(url)) {
      mapText = readFileSync(fileURLToPath(url), 'utf8');
    } else {
      const mapPath = resolve(dirname(fullPath), toPosixPath(url.split(/[?#]/)[0]));
      mapText = readFileSync(mapPath, 'utf8');
    }
    return normalizeSourceMap(JSON.parse(mapText));
  } catch {
    return null;
  }
}

function confirmCredentialAtSource(location, token) {
  const content = location.contentMap?.sourcesContent?.[location.sourceIndex];
  if (typeof content !== 'string') return false;
  const sourceLines = content.split('\n');
  if (location.line < 0 || location.line >= sourceLines.length) return false;
  const sourceLine = sourceLines[location.line];
  const column = location.column;
  if (column >= 0 && column + token.length <= sourceLine.length
    && sourceLine.slice(column, column + token.length) === token) {
    return true;
  }
  const tokenAt = sourceLine.indexOf(token);
  return tokenAt !== -1 && column >= tokenAt && column <= tokenAt + token.length;
}

function scanScriptCredentials({ file, fullPath, text, locations }) {
  const lineStarts = [0];
  for (let i = 0; i < text.length; i += 1) {
    if (text.charCodeAt(i) === 10) lineStarts.push(i + 1);
  }
  const sourceMap = loadSourceMapForScript(fullPath, text);
  CREDENTIAL_PATTERN.lastIndex = 0;
  let match;
  while ((match = CREDENTIAL_PATTERN.exec(text)) !== null) {
    const index = match.index;
    let low = 0;
    let high = lineStarts.length;
    while (low < high) {
      const middle = (low + high) >> 1;
      if (lineStarts[middle] <= index) low = middle + 1;
      else high = middle;
    }
    const line0 = low - 1;
    const column0 = index - lineStarts[line0];
    const mapped = sourceMap ? locateSourceMap(sourceMap, line0, column0) : null;
    const confirmed = mapped ? confirmCredentialAtSource(mapped, match[0]) : false;
    locations.push({
      file,
      line: line0 + 1,
      column: column0 + 1,
      source: mapped ? mapped.source : null,
      source_line: mapped ? mapped.line + 1 : null,
      source_column: mapped ? mapped.column + 1 : null,
      confirmed,
    });
  }
}

export function benchmark(cfg, dir) {
  const src = JSON.parse(readFileSync(cfg, 'utf8'));
  const t0 = process.hrtime.bigint();
  const c = cleanWikiConfig(src), a = auditWikiUi(dir);
  return {
    ok: true, spaces: (c.config.spaces || []).length, removed: c.removed,
    duplicate_paths: c.duplicate_paths.length, inherit_cycles: c.inherit_cycles.length,
    orphan_assets: a.orphan_assets.length, broken_refs: a.broken_refs.length,
    sri_issues: a.sri_issues.length, module_cycles: a.module_cycles.length,
    credentials: a.credential_locations.length,
    seconds: Number(process.hrtime.bigint() - t0) / 1e9,
    rss_bytes: process.resourceUsage().maxRSS * 1024,
  };
}

function main([cmd, a, b]) {
  if (cmd === 'clean') return cleanWikiConfig(JSON.parse(readFileSync(a, 'utf8')));
  if (cmd === 'audit') return auditWikiUi(a);
  if (cmd === 'bench') return benchmark(a, b);
  throw new Error('usage: node wikiguard.mjs clean CONFIG | audit DIRECTORY | bench CONFIG DIRECTORY');
}

if (process.argv[1] && import.meta.url === pathToFileURL(realpathSync(process.argv[1])).href) {
  console.log(JSON.stringify(main(process.argv.slice(2))));
}
