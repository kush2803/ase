# fmt: off

from typing import IO, Type, Union

import numpy as np

from ase import Atoms, units
from ase.io.trajectory import Trajectory
from ase.optimize.fire import FIRE
from ase.optimize.optimize import Dynamics, Optimizer
from ase.parallel import world


class BasinHopping(Dynamics):
	"""Basin hopping algorithm.

	After Wales and Doye, J. Phys. Chem. A, vol 101 (1997) 5111-5116

	and

	David J. Wales and Harold A. Scheraga, Science, Vol. 285, 1368 (1999)
	"""

	def __init__(
		self,
		atoms: Atoms,
		temperature: float = 100 * units.kB,
		optimizer: Type[Optimizer] = FIRE,
		fmax: float = 0.1,
		dr: float = 0.1,
		logfile: Union[IO, str] = '-',
		trajectory: str = 'lowest.traj',
		optimizer_logfile: str = '-',
		local_minima_trajectory: str = 'local_minima.traj',
		adjust_cm: bool = True,
		save_hop_trajectories=True,
		cluster_symbol=None,
		opt_maxstep=1000,
	):
		"""Parameters:

		atoms: Atoms object
			The Atoms object to operate on.

		trajectory: string
			Trajectory file used to store optimisation path.

		logfile: file object or str
			If *logfile* is a string, a file with that name will be opened.
			Use '-' for stdout.
			
		save_hop_trajectories: boolean
			Used for saving the optimisation trajectories of the rattled geometry
			TODO: match the trajectory id with BH id to prevent overwriting
			
		cluster_symbol: None, or list of element symbols(str)
			Defines the atoms that needs to be rattled. None rattles all elements equally.
            Specific elements can be rattled by providing element symbols as a string list.
            TODO: make this more generic by replacing with a mask functionality
			
		opt_maxstep: Int
			maximum number of optimisation step during relaxation of each rattled geometry. 
		"""
		self.save_hop_trajectories = save_hop_trajectories
		self.step_counter = 0
		self.cluster_symbol = cluster_symbol
		self.kT = temperature
		self.optimizer = optimizer
		self.opt_maxstep = opt_maxstep
		self.fmax = fmax
		self.dr = dr
		if adjust_cm:
			self.cm = atoms.get_center_of_mass()
		else:
			self.cm = None

		self.optimizer_logfile = optimizer_logfile
		self.lm_trajectory = local_minima_trajectory
		if isinstance(local_minima_trajectory, str):
			self.lm_trajectory = self.closelater(
				Trajectory(local_minima_trajectory, 'w', atoms))

		Dynamics.__init__(self, atoms, logfile, trajectory)
		self.initialize()

	def todict(self):
		d = {'type': 'optimization',
			 'optimizer': self.__class__.__name__,
			 'local-minima-optimizer': self.optimizer.__name__,
			 'temperature': self.kT,
			 'max-force': self.fmax,
			 'maximal-step-width': self.dr}
		return d

	def initialize(self):
		positions = self.optimizable.get_x().reshape(-1, 3)
		self.positions = np.zeros_like(positions)
		self.Emin = self.get_energy(positions) or 1.e32
		self.rmin = self.optimizable.get_x().reshape(-1, 3)
		self.positions = self.optimizable.get_x().reshape(-1, 3)
		self.call_observers()
		self.log(-1, self.Emin, self.Emin)

	def run(self, steps):
		"""Hop the basins for defined number of steps."""

		ro = self.positions
		Eo = self.get_energy(ro)

		for step in range(steps):
			self.step_counter = step
			
			En = None
			while En is None:
				rn = self.move(ro)
				En = self.get_energy(rn, step_id=step)

			if En < self.Emin:
				# new minimum found
				self.Emin = En
				self.rmin = self.optimizable.get_x().reshape(-1, 3)
				self.call_observers()
			self.log(step, En, self.Emin)

			accept = np.exp((Eo - En) / self.kT) > np.random.uniform()
			if accept:
				ro = rn.copy()
				Eo = En

	def log(self, step, En, Emin):
		if self.logfile is None:
			return
		name = self.__class__.__name__
		self.logfile.write('%s: step %d, energy %15.6f, emin %15.6f\n'
						   % (name, step, En, Emin))

	def _atoms(self):
		from ase.optimize.optimize import OptimizableAtoms
		assert isinstance(self.optimizable, OptimizableAtoms)
		# Some parts of the basin code cannot work on Filter objects.
		# They evidently need an actual Atoms object - at least until
		# someone changes the code so it doesn't need that.
		return self.optimizable.atoms

	def move(self, ro):
		"""Move atoms by a random step."""
		atoms = self._atoms()
		# displace coordinates
		disp = np.random.uniform(-1., 1., (len(atoms), 3))
		
		if self.cluster_symbol is not None:
			# Apply displacement only to the specified cluster atoms
			targets = [self.cluster_symbol] if isinstance(self.cluster_symbol, str) else self.cluster_symbol
				
			# Create mask: 1.0 if the symbol is in our target list, else 0.0
			mask = np.array([[1.0 if s in targets else 0.0] 
						 for s in atoms.get_chemical_symbols()])
		else:
			# Apply displacement to all atoms equally
			mask = 1.0
            
		rn = ro + self.dr * disp * mask
        
		atoms.set_positions(rn)
		if self.cm is not None:
			cm = atoms.get_center_of_mass()
			atoms.translate(self.cm - cm)
		rn = atoms.get_positions()
		world.broadcast(rn, 0)
		atoms.set_positions(rn)
		return atoms.get_positions()

	def get_minimum(self):
		"""Return minimal energy and configuration."""
		atoms = self._atoms().copy()
		atoms.set_positions(self.rmin)
		return self.Emin, atoms

	def get_energy(self, positions,step_id=None):
			"""Return the energy with optional trajectory saving."""
			if np.any(self.positions != positions):
				self.positions = positions
				self.optimizable.set_x(positions.ravel())

				# Check the user-defined control flag
				if self.save_hop_trajectories:
					current_id = step_id if step_id is not None else self.step_counter
					hop_traj_name = f'hop_relaxation_{self.step_counter}.traj'
					#self.step_counter += 1
				else:
					hop_traj_name = None # Optimizer will not save a file if None

				with self.optimizer(self.optimizable,
									logfile=self.optimizer_logfile,
									trajectory=hop_traj_name) as opt:
					opt.run(fmax=self.fmax, steps=self.opt_maxstep)

				if self.lm_trajectory is not None:
					self.lm_trajectory.write(self.optimizable)

				self.energy = self.optimizable.get_value()
			return self.energy

